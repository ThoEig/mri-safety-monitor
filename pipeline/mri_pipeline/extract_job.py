"""Monthly extraction job, writing directly to the database (Turso by default).

  python -m mri_pipeline.extract_job                      # last 90 days (catches late/updated reports)
  python -m mri_pipeline.extract_job --start 2023-04-20   # catch-up / backfill
  add --local <sqlite> to target a local file

New reports get "Awaiting LLM Analysis" in all LLM fields. Reports already stored are left alone,
unless openFDA now has a revised version (report text, event type, device, manufacturer or product code
changed): then only its "Original" cells are updated and it goes back to "Awaiting LLM Analysis" for
re-analysis; LLM cells stay until then (Thomas, 2026-12-10). --no-refresh turns that off; --max-refresh caps it per run (default 2000).
Afterwards the identifiers of new rows are double-checked against openFDA.
"""
from __future__ import annotations

import argparse
from datetime import date, timedelta

from . import db, rules, store
from .openfda import OpenFDAClient, QuotaReached



# Fields that come straight from the source report. When one of them differs from the stored row,
# the source revised the report (e.g. an FDA supplemental report).
REVISION_FIELDS = ["original_text", "reported_event_type", "reported_device", "reported_manufacturer", "device_code"]
# Columns that are always "Original" (straight from the source record).
ORIGINAL_ONLY = REVISION_FIELDS + ["date_reported", "record_type", "report_link"]


def _norm(v) -> str:
    return " ".join(str(v or "").split())


def upsert_batch(st, rows: list[dict], mri_only: bool, refresh: bool = False, budget: list | None = None) -> dict:
    """New reports are inserted. Reports already stored are skipped, unless refresh=True (Thomas, 2026-12-10:
    "Refresh and re-run LLM"): then for a stored report whose source fields were revised, only the "Original" cells
    are updated (pure source columns, and sourced columns whose source is Original); LLM cells are not touched,
    but mri_incident goes back to "Awaiting LLM Analysis" so the LLM jobs analyse it again.
    Unchanged reports are never touched. budget=[n] caps the number of refreshes (shared across calls)."""
    stats = {"inserted": 0, "refreshed": 0, "unchanged": 0, "refresh_capped": 0}
    if mri_only:
        rows = [r for r in rows if r["mri_incident"] != db.FILTERED]
    if not rows:
        return stats
    ids = [r["incident_id"] for r in rows]
    old = {r["incident_id"]: r for r in st.query(
        f"SELECT incident_id, {','.join(REVISION_FIELDS)} FROM incidents WHERE incident_id IN "
        f"({','.join('?' * len(ids))})", tuple(ids))}
    stmts = []
    for r in rows:
        o = old.get(r["incident_id"])
        if o is None:
            stmts.append(db.insert_sql(r)); stats["inserted"] += 1
        elif refresh and any(_norm(r.get(c)) != _norm(o.get(c)) for c in REVISION_FIELDS):
            if budget is not None and budget[0] <= 0:
                stats["refresh_capped"] += 1
                continue
            # Only cells that come from the source ("Original") are updated; LLM-filled cells stay as they are
            # until the LLM re-analyses the row (Thomas, 2026-12-10).
            upd = {c: r.get(c) for c in ORIGINAL_ONLY if c in r}
            for c in db.SOURCED:
                if r.get(f"{c}_source") == "Original":
                    upd[c], upd[f"{c}_source"] = r[c], "Original"
            upd["mri_incident"] = db.AWAITING  # queue it for the LLM jobs again
            stmts.append((f"UPDATE incidents SET {','.join(c + '=?' for c in upd)} WHERE incident_id=?",
                          tuple(upd.values()) + (r["incident_id"],)))
            stats["refreshed"] += 1
            if budget is not None:
                budget[0] -= 1
        else:
            stats["unchanged"] += 1
    if stmts:
        st.execute_many(stmts)
    return stats


def _add(totals: dict, stats: dict) -> None:
    for k, v in stats.items():
        totals[k] = totals.get(k, 0) + v


def verify_new(st, client: OpenFDAClient) -> tuple[int, int]:
    ok = bad = 0
    while True:
        rows = st.query("SELECT incident_id, database_identifier, date_reported FROM incidents "
                        "WHERE mri_incident != ? AND link_verified IS NULL AND database_name LIKE 'FDA MAUDE%' LIMIT 100",
                        (db.FILTERED,))
        if not rows:
            return ok, bad
        keys = " OR ".join(r["database_identifier"] for r in rows)
        found = {}
        for rec in client._get({"search": f"mdr_report_key:({keys})", "limit": 100}).get("results", []):
            found.setdefault(rec.get("mdr_report_key"), []).append(rec)
        now, stmts = db.now(), []
        for r in rows:
            recs = found.get(r["database_identifier"], [])
            d = recs[0].get("date_received", "") if len(recs) == 1 else ""
            good = len(recs) == 1 and f"{d[:4]}-{d[4:6]}-{d[6:]}" == r["date_reported"]
            ok += good
            bad += not good
            stmts.append(("UPDATE incidents SET link_verified=?, link_checked_at=? WHERE incident_id=?",
                          ("Verified" if good else "Failed", now, r["incident_id"])))
        st.execute_many(stmts)


def main(argv=None):
    p = argparse.ArgumentParser()
    p.add_argument("--start", type=date.fromisoformat)
    p.add_argument("--end", type=date.fromisoformat)
    p.add_argument("--lookback-days", type=int, default=90)
    p.add_argument("--max-requests", type=int, default=900)
    p.add_argument("--local")
    p.add_argument("--no-refresh", action="store_true", help="never update stored reports (pure insert-only)")
    p.add_argument("--max-refresh", type=int, default=2000, help="max revised reports updated per run")
    p.add_argument("--all-reports", action="store_true",
                   help="also store reports the keyword filter rejected (default: MRI candidates only)")
    a = p.parse_args(argv)
    end = a.end or date.today()
    st = store.connect(a.local)
    for stmt in db.SCHEMA.split(";"):
        if stmt.strip():
            st.query(stmt)
    start = a.start
    if not start:
        # last 90 days, or earlier if a previous run stopped before reaching today
        start = end - timedelta(days=a.lookback_days)
        newest = st.query("SELECT max(date_reported) d FROM incidents WHERE database_name LIKE 'FDA MAUDE%'")[0]["d"]
        if newest and date.fromisoformat(newest) < start:
            start = date.fromisoformat(newest)
    client = OpenFDAClient(max_requests=a.max_requests)
    started = db.now()
    batch, fetched, mri, last = [], 0, 0, None
    totals, budget = {}, [a.max_refresh]
    try:
        for rec in client.iter_range(start, end):
            row = rules.normalise(rec)
            batch.append(row)
            fetched += 1
            mri += row["mri_incident"] != db.FILTERED
            last = row["date_reported"]
            if len(batch) >= 200:
                _add(totals, upsert_batch(st, batch, not a.all_reports, not a.no_refresh, budget))
                batch = []
                if fetched % 2000 == 0:
                    print(f"  {fetched} reports written, at {last}", flush=True)
    except QuotaReached:
        print(f"openFDA request budget reached; resume with --start {last}", flush=True)
    if batch:
        _add(totals, upsert_batch(st, batch, not a.all_reports, not a.no_refresh, budget))
    try:
        ok, bad = verify_new(st, client)
    except QuotaReached:
        ok = bad = "deferred"
    st.query("INSERT INTO pipeline_runs (started_at, finished_at, window_start, window_end, fetched, mri_incidents,"
             " llm_classified, api_requests) VALUES (?,?,?,?,?,?,?,?)",
             (started, db.now(), start.isoformat(), str(last or end), fetched, mri, 0, client.requests_made))
    print(f"Done: {fetched} reports ({mri} MRI candidates) written for {start}..{last or end}; "
          f"links verified {ok}, failed {bad}; {client.requests_made} openFDA requests.")
    print(f"Stored: {totals.get('inserted', 0)} new, {totals.get('refreshed', 0)} revised by the source (Original cells "
          f"updated, back to Awaiting LLM Analysis), {totals.get('unchanged', 0)} unchanged, "
          f"{totals.get('refresh_capped', 0)} revisions left for next run (--max-refresh).")


if __name__ == "__main__":
    main()
