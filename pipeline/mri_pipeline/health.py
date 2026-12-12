"""Health checks (safety net): compare each source with Turso and fill gaps with the
source's own extraction code.

  python -m mri_pipeline.health fda            # FDA MAUDE via openFDA
  python -m mri_pipeline.health mhra           # UK MHRA Field Safety Notices
  python -m mri_pipeline.health all --dry-run  # report only, write nothing
  python -m mri_pipeline.health all            # mid-month check of every source (health_sources.py)

How it decides what is missing
------------------------------
FDA: ONE openFDA request (count=date_received on the same MRI search clause the
extraction uses) gives the number of hits per day for all history. Months are
compared with the `health_ledger` table. A month is re-checked when it was never
verified, when openFDA now reports a different number of hits (late or removed
reports), or when Turso holds fewer rows than at the last check. Re-checking a
month = fetch it with OpenFDAClient.iter_window, run rules.normalise (same keyword
filter as the extraction), and insert the candidates that are not in `incidents`
via extract_job.upsert_batch. Existing rows are never touched.

MHRA: the GOV.UK search API lists every weekly FSN page (a few requests). Pages not
yet verified (or published recently) are parsed with mhra_fsn.parse_week. A notice is
fine when it is in `incidents` or the ledger `health_seen` already holds its verdict
(not MRI relevant / IVD). Otherwise its letter is fetched and the same extraction
steps as mhra_fsn.run are applied (IVD skip, fetch_letter, mri_relevant, to_row).
For old, verified pages only the stored notices are re-checked (no web requests).

Limits: both checks stop at a request budget (--max-requests for openFDA,
--max-letters for MHRA PDFs) and continue on the next run. Months / weeks at or
after the extraction frontier are left to the regular extraction jobs.
"""
from __future__ import annotations

import argparse
import json
from collections import Counter
from datetime import date, timedelta

from . import db, store

FDA, MHRA = "FDA MAUDE", "UK MHRA FSN"

SCHEMA = [
    "CREATE TABLE IF NOT EXISTS health_ledger (source TEXT, period TEXT, source_count INTEGER,"
    " stored_count INTEGER, missing_found INTEGER, status TEXT, checked_at TEXT, PRIMARY KEY (source, period))",
    "CREATE TABLE IF NOT EXISTS health_seen (source TEXT, record_key TEXT, period TEXT, verdict TEXT,"
    " checked_at TEXT, PRIMARY KEY (source, record_key))",
    "CREATE TABLE IF NOT EXISTS health_runs (run_id INTEGER PRIMARY KEY AUTOINCREMENT, source TEXT,"
    " started_at TEXT, finished_at TEXT, dry_run INTEGER, periods_checked INTEGER, periods_suspect INTEGER,"
    " periods_verified INTEGER, missing_found INTEGER, rows_written INTEGER, requests INTEGER, notes TEXT)",
]


def ensure_schema(st) -> None:
    for s in SCHEMA:
        st.query(s)


def _rows(st, sql, params=()) -> list[dict]:
    """Read a health table; empty when it doesn't exist yet (dry runs never create it)."""
    try:
        return st.query(sql, params)
    except Exception as e:
        if "no such table" in str(e).lower():
            return []
        raise


def _ledger(st, source: str) -> dict[str, dict]:
    return {r["period"]: r for r in _rows(st, "SELECT * FROM health_ledger WHERE source=?", (source,))}


def _set_ledger(st, source, period, source_count, stored_count, missing, status="ok"):
    st.query("INSERT INTO health_ledger VALUES (?,?,?,?,?,?,?) ON CONFLICT(source, period) DO UPDATE SET"
             " source_count=excluded.source_count, stored_count=excluded.stored_count,"
             " missing_found=excluded.missing_found, status=excluded.status, checked_at=excluded.checked_at",
             (source, period, source_count, stored_count, missing, status, db.now()))


def _log_run(st, source, started, dry, stats, notes=""):
    if dry:
        return  # dry runs are strictly read-only
    st.query("INSERT INTO health_runs (source, started_at, finished_at, dry_run, periods_checked, periods_suspect,"
             " periods_verified, missing_found, rows_written, requests, notes) VALUES (?,?,?,?,?,?,?,?,?,?,?)",
             (source, started, db.now(), int(dry), stats["periods_checked"], stats["periods_suspect"],
              stats["periods_verified"], stats["missing_found"], stats["rows_written"], stats["requests"], notes))


def _month_bounds(m: str) -> tuple[date, date]:
    start = date.fromisoformat(m + "-01")
    nxt = (start.replace(day=28) + timedelta(days=4)).replace(day=1)
    return start, nxt - timedelta(days=1)


# ===================================================================== FDA
def check_fda(st, max_requests: int = 300, dry_run: bool = False, until: str | None = None,
              log=print) -> dict:
    from . import rules
    from .extract_job import upsert_batch
    from .openfda import OpenFDAClient, QuotaReached, mri_search_clause

    started = db.now()
    client = OpenFDAClient(max_requests=max_requests)
    daily = client._get({"search": mri_search_clause(), "count": "date_received"}).get("results", [])
    src = Counter()
    for d in daily:
        src[f"{d['time'][:4]}-{d['time'][4:6]}"] += d["count"]

    like = "FDA MAUDE%"
    stored = {r["m"]: r["n"] for r in st.query(
        "SELECT substr(date_reported,1,7) m, count(*) n FROM incidents WHERE database_name LIKE ? GROUP BY m",
        (like,))}
    frontier = st.query("SELECT max(date_reported) d FROM incidents WHERE database_name LIKE ?", (like,))[0]["d"]
    # months at/after the extraction frontier belong to the extraction jobs (and a running backfill)
    cutoff = min(x for x in [(frontier or "0000-00")[:7], until] if x)
    ledger = _ledger(st, FDA)

    suspects = []
    for m in sorted(set(src) | set(stored)):
        if m >= cutoff:
            continue
        led, n_src, n_db = ledger.get(m), src.get(m, 0), stored.get(m, 0)
        if not led or led["status"] != "ok":
            suspects.append((2, m, "never verified"))
        elif led["source_count"] != n_src:
            suspects.append((0, m, f"openFDA hits {led['source_count']} -> {n_src}"))
        elif n_db < (led["stored_count"] or 0):
            suspects.append((1, m, f"Turso rows {led['stored_count']} -> {n_db}"))
    # changes first, then never-verified months newest first
    suspects.sort(key=lambda s: (s[0], "" if s[0] < 2 else "~" + "".join(chr(255 - ord(c)) for c in s[1])))

    stats = dict(periods_checked=len([m for m in set(src) | set(stored) if m < cutoff]),
                 periods_suspect=len(suspects), periods_verified=0, missing_found=0, rows_written=0,
                 requests=0, missing_ids=[], orphans=0, cutoff=cutoff)
    log(f"FDA: {stats['periods_checked']} months before {cutoff}, {len(suspects)} to verify")
    try:
        for _, m, why in suspects:
            n_src = src.get(m, 0)
            need = 1 + -(-n_src // client.page_size)
            if max_requests and client.requests_made + need > max_requests:
                log(f"  budget reached before {m}; continues next run")
                break
            start, end = _month_bounds(m)
            rows = {}
            for rec in client.iter_window(start, end) if n_src else []:
                row = rules.normalise(rec)
                if row["mri_incident"] != db.FILTERED:
                    rows[row["incident_id"]] = row
            have = {r["incident_id"] for r in st.query(
                "SELECT incident_id FROM incidents WHERE database_name LIKE ? AND date_reported BETWEEN ? AND ?",
                (like, start.isoformat(), end.isoformat()))}
            missing = sorted(set(rows) - have)
            orphans = len(have - set(rows))  # in Turso but no longer a candidate at openFDA: report only
            stats["orphans"] += orphans
            stats["missing_found"] += len(missing)
            stats["missing_ids"] += missing[:50]
            if missing and not dry_run:
                upsert_batch(st, [rows[i] for i in missing], True)
                stats["rows_written"] += len(missing)
            if missing or orphans or why != "never verified":
                log(f"  {m}: {why}; {len(rows)} candidates at openFDA, {len(have)} in Turso, "
                    f"{len(missing)} missing{'' if dry_run else ' (inserted)'}, {orphans} only in Turso")
            if not dry_run:
                _set_ledger(st, FDA, m, n_src, len(have) + len(missing), len(missing))
            stats["periods_verified"] += 1
    except QuotaReached:
        log("  openFDA request budget reached; continues next run")
    stats["requests"] = client.requests_made
    _log_run(st, FDA, started, dry_run, stats, f"cutoff {cutoff}; orphans {stats['orphans']}")
    return stats


# ===================================================================== MHRA
def _process_notice(e: dict, archive, st, dry_run: bool) -> tuple[str, dict | None]:
    """mhra_fsn.process_notice (the extraction's own per-notice steps), then upsert if MRI relevant."""
    from . import mhra_fsn as m
    verdict, row, _ = m.process_notice(e, archive)
    if row and not dry_run:
        st.execute_many([db.upsert_sql(row)])
    return verdict, row


def check_mhra(st, max_letters: int = 150, dry_run: bool = False, until: str | None = None,
               refresh_days: int = 120, since: str = "2014-01-01", log=print) -> dict:
    from . import mhra_fsn as m

    started = db.now()
    stats = dict(periods_checked=0, periods_suspect=0, periods_verified=0, missing_found=0, rows_written=0,
                 requests=0, missing_ids=[], letters=0, vanished=[])
    # weeks newer than this are left to the regular MHRA job (default: its 90-day window minus a margin)
    cutoff = until or (date.today() - timedelta(days=60)).isoformat()
    pages = [p for p in m.weekly_pages(date.fromisoformat(since)) if p["public_timestamp"][:10] < cutoff]
    pages.sort(key=lambda p: p["public_timestamp"], reverse=True)
    ledger = _ledger(st, MHRA)
    seen = {r["record_key"]: r for r in _rows(st, "SELECT * FROM health_seen WHERE source=?", (MHRA,))}
    have = {r["incident_id"] for r in st.query(
        "SELECT incident_id FROM incidents WHERE database_name=?", (m.DATABASE_NAME,))}
    stats["periods_checked"] = len(pages)
    refresh_from = (date.today() - timedelta(days=refresh_days)).isoformat()

    # 1) notices known to be stored must still be there (no web requests)
    for key, r in seen.items():
        if r["verdict"] == "stored" and key not in have:
            stats["vanished"].append(key)
            ledger.pop(r["period"], None)  # force that week to be re-checked
    archive, budget_hit = m.Archive(), False
    log(f"MHRA: {len(pages)} weekly pages before {cutoff}; {len(stats['vanished'])} stored notices vanished")

    # phase 1: list the notices of every week that still needs checking (GOV.UK only, no letters)
    weeks = []  # (link, pub, entries, todo, n_stored, ledger row)
    for p in pages:
        link, pub = m.GOVUK + p["link"], p["public_timestamp"][:10]
        led = ledger.get(link)
        if led and led["status"] == "ok" and pub < refresh_from:
            continue
        entries = m.parse_week(p)
        stats["requests"] += 1
        todo, n_stored, newly_stored = [], 0, []
        for e in entries:
            iid = m.to_row(e, "", "")["incident_id"]
            v = seen.get(iid, {}).get("verdict")
            if iid in have:
                n_stored += 1
                if v != "stored":
                    newly_stored.append(iid)
            elif v in ("not_mri", "ivd_skipped"):
                pass
            elif v == "letter_failed" and seen[iid]["checked_at"][:10] > refresh_from:
                pass  # dead letter link: retried at most every refresh_days
            else:
                todo.append((iid, e))
        if not dry_run and newly_stored:
            st.execute_many([("INSERT OR REPLACE INTO health_seen VALUES (?,?,?,?,?)",
                              (MHRA, i, link, "stored", db.now())) for i in newly_stored])
        if not todo:
            if not dry_run and (not led or led["status"] != "ok" or led["source_count"] != len(entries)):
                _set_ledger(st, MHRA, link, len(entries), n_stored, 0)
            stats["periods_verified"] += 1
            continue
        stats["periods_suspect"] += 1
        weeks.append([link, pub, entries, todo, n_stored])

    # phase 2: fetch letters. Notices whose listing already names MRI come first (they are the
    # certain gaps), then the rest, newest week first, until the letter budget is used up.
    def obvious(e):
        return bool(m.MRI_DEVICE.search(" ".join([e["title"], *e["details"]])))
    queue = [(not obvious(e), -i, w, iid, e) for i, w in enumerate(weeks) for iid, e in w[3]]
    queue.sort(key=lambda q: (q[0], -q[1]))
    done_per_week: dict[str, int] = {}
    for _, _, w, iid, e in queue:
        if max_letters and stats["letters"] >= max_letters:
            budget_hit = True
            log(f"  letter budget ({max_letters}) used up; {len(queue) - sum(done_per_week.values())} notices "
                "left for the next run")
            break
        link, pub = w[0], w[1]
        verdict, row = _process_notice(e, archive, st, dry_run)
        stats["letters"] += verdict != "ivd_skipped"
        done_per_week[link] = done_per_week.get(link, 0) + 1
        if verdict == "stored":
            w[4] += 1
            stats["missing_found"] += 1
            stats["rows_written"] += 0 if dry_run else 1
            stats["missing_ids"].append(iid)
            log(f"  {pub}: missing MRI notice {iid} {e['title'][:70]}{'' if dry_run else ' (inserted)'}")
        if not dry_run:
            st.query("INSERT OR REPLACE INTO health_seen VALUES (?,?,?,?,?)", (MHRA, iid, link, verdict, db.now()))
    for link, pub, entries, todo, n_stored in weeks:
        if done_per_week.get(link, 0) == len(todo):
            stats["periods_verified"] += 1
            if not dry_run:
                found = sum(1 for i, _ in todo if i in stats["missing_ids"])
                _set_ledger(st, MHRA, link, len(entries), n_stored, found)
    stats["requests"] += stats["letters"]
    _log_run(st, MHRA, started, dry_run, stats,
             f"cutoff {cutoff}; letters {stats['letters']}; vanished {len(stats['vanished'])}"
             + ("; budget reached" if budget_hit else ""))
    return stats


ORDER = ["integrity", "fda", "mhra", "swissmedic", "bfarm", "igj", "ansm", "hpra", "coded", "pmda", "pubmed",
         "fda-recall", "ismrm"]


def main(argv=None):
    from . import health_sources as hs
    ap = argparse.ArgumentParser(description="Health checks; 'all' = the mid-month check of every source")
    ap.add_argument("source", nargs="+", choices=ORDER + ["all"])
    ap.add_argument("--dry-run", action="store_true", help="report gaps, write nothing at all")
    ap.add_argument("--max-requests", type=int, default=250, help="openFDA request budget (~1.4 s each; keeps a run under ~6 min)")
    ap.add_argument("--max-letters", type=int, default=150, help="letter (PDF) budget per FSN source")
    ap.add_argument("--refresh-days", type=int, default=hs.LOOKBACK_DAYS,
                    help="MHRA: re-read weekly pages published within this many days (default 2 years)")
    ap.add_argument("--since", help="FSN sources except MHRA: ISO date, default 2 years back")
    ap.add_argument("--until", help="FDA: YYYY-MM, MHRA: YYYY-MM-DD; check only before this")
    ap.add_argument("--local")
    a = ap.parse_args(argv)
    st = store.connect(a.local)
    if not a.dry_run:
        ensure_schema(st)
    todo = ORDER if "all" in a.source else [s for s in ORDER if s in a.source]
    one = len(todo) == 1
    out, failed = {}, []
    for name in todo:
        print(f"\n=== health {name} ({db.now()[:16]})", flush=True)
        try:  # one failing source must not stop the others
            if name == "integrity":
                r = hs.check_integrity(st, a.dry_run)
            elif name == "fda":
                r = check_fda(st, a.max_requests, a.dry_run, a.until if one else None)
            elif name == "mhra":
                r = check_mhra(st, a.max_letters, a.dry_run, a.until if one else None, a.refresh_days)
            elif name in hs.LISTED:
                r = hs.check_listed(st, hs.LISTED[name](), a.max_letters, a.dry_run, a.since)
            else:
                r = hs.FULL[name](st, a.dry_run)
            out[name] = r
        except Exception as e:
            import traceback
            traceback.print_exc()
            failed.append(name)
            out[name] = {"error": f"{type(e).__name__}: {e}"}
    print(json.dumps(out, indent=1, default=str))
    print(summary(out, failed))
    if failed:
        raise SystemExit(f"health checks failed: {', '.join(failed)}")
    return out


def summary(out: dict, failed: list) -> str:
    """One line per source, for the scheduled task's report."""
    lines = []
    for name, r in out.items():
        if "error" in r:
            lines.append(f"{name}: FAILED ({r['error'][:120]})")
            continue
        parts = r.values() if name == "coded" else [r]
        for p in parts:
            bits = [f"{p.get('missing_found', 0)} missing found"]
            if p.get("vanished"):
                bits.append(f"{len(p['vanished'])} only in Turso")
            if p.get("orphans"):
                bits.append(f"{p['orphans']} only in Turso")
            if p.get("pending"):
                bits.append(f"{p['pending']} notices left for next run")
            if name == "integrity":
                bits = [f"{p.get('periods_suspect', 0)} databases with findings"]
            lines.append(f"{name}: " + ", ".join(bits))
    return "SUMMARY\n" + "\n".join(lines)


if __name__ == "__main__":
    main()
