"""Health checks for the sources other than FDA MAUDE and UK MHRA (those two live in health.py), plus a
database-wide integrity check. Called by `python -m mri_pipeline.health <source>|all`.

Thomas (2026-12-12): one mid-month check over ALL pulled data; look back 2 years where late additions are
possible. Every check is INSERT-ONLY: a record the source has and Turso lacks is inserted with the source's
own extraction code; rows in Turso are never changed or deleted. Rows that the source no longer lists are
only reported ("vanished").

Two kinds of source:

* Listed sources with one letter (PDF) per notice: Swissmedic, BfArM, IGJ, ANSM, HPRA. The source's list
  of notices of the last 2 years is read (cheap). A notice is fine when it is in `incidents` or
  `health_seen` holds its verdict (not MRI relevant, IVD). Other notices go through the extraction's own
  per-notice steps, notices whose title already names MRI first, until the letter budget is used up; the
  rest follows in the next run. ANSM, HPRA and Swissmedic had a full backfill on 2026-12-09 that
  letter-checked every listed notice, so their not-stored notices published before that date are recorded
  as `backfill_checked` without a download (MRI-obvious titles are still fetched).
* Sources read completely by every run: FDA recalls, Brazil ANVISA + Health Canada (coded), Japan PMDA,
  PubMed (PMID list over all years; cheap), ISMRM (the last 2 programmes). Missing records are inserted;
  records only in Turso are reported.
"""
from __future__ import annotations

import csv
import io
import re
from dataclasses import dataclass, field
from datetime import date, timedelta
from typing import Callable

from . import db

LOOKBACK_DAYS = 730          # Thomas 2026-12-12: 2 years
BACKFILL_CHECKED = "2026-12-09"  # full letter-checked backfills of ANSM, HPRA, Swissmedic ran on this day
FINAL = ("not_mri", "ivd_skipped", "backfill_checked")


def _since(days: int = LOOKBACK_DAYS) -> str:
    return (date.today() - timedelta(days=days)).isoformat()


def _stored(st, dbname: str, col: str = "incident_id") -> dict[str, str]:
    return {r["k"]: r["d"] or "" for r in st.query(
        f"SELECT {col} k, date_reported d FROM incidents WHERE database_name=?", (dbname,))}


def _new_stats(**extra) -> dict:
    return dict(periods_checked=0, periods_suspect=0, periods_verified=0, missing_found=0, rows_written=0,
                requests=0, missing_ids=[], vanished=[], **extra)


# ===================================================================== listed sources (letters)
@dataclass
class Item:
    key: str        # incident_id the extraction would give it
    date: str       # ISO publication date (period = YYYY-MM)
    obvious: bool   # the listing itself names MRI: fetched first, never seeded
    entry: dict


@dataclass
class Listed:
    name: str                                    # CLI name
    database_name: str
    listing: Callable[[str], list[Item]]         # since -> items
    process: Callable[[Item], tuple[str, dict | None]]  # -> (verdict, row): stored | not_mri | ivd_skipped
    seed_before: str | None = None               # see BACKFILL_CHECKED
    complete: bool = True                        # listing holds every notice since `since` (vanished check)
    exists: Callable[[str], bool] | None = None  # fallback check for rows missing from an incomplete listing
    notes: list = field(default_factory=list)


def check_listed(st, src: Listed, max_letters: int = 150, dry_run: bool = False, since: str | None = None,
                 log=print) -> dict:
    from .health import _ledger, _log_run, _rows, _set_ledger

    started, since = db.now(), since or _since()
    stats = _new_stats(letters=0, seeded=0)
    items = [i for i in src.listing(since) if i.date >= since or not i.date]
    items = list({i.key: i for i in items}.values())
    have = _stored(st, src.database_name)
    seen = {r["record_key"]: r for r in _rows(st, "SELECT * FROM health_seen WHERE source=?", (src.database_name,))}
    retry_after = _since(120)
    log(f"{src.name}: {len(items)} notices listed since {since}, {len(have)} rows in Turso")

    todo, writes = [], []
    for it in items:
        v = seen.get(it.key, {}).get("verdict")
        if it.key in have:
            if v != "stored":
                writes.append((it.key, it.date[:7], "stored"))
        elif v in FINAL:
            pass
        elif v == "letter_failed" and seen[it.key]["checked_at"][:10] > retry_after:
            pass
        elif src.seed_before and it.date and it.date < src.seed_before and not it.obvious and not v:
            writes.append((it.key, it.date[:7], "backfill_checked"))
            stats["seeded"] += 1
        else:
            todo.append(it)
    todo.sort(key=lambda i: (not i.obvious, "".join(chr(255 - ord(c)) for c in i.date)))  # obvious, newest first

    done = set()
    for it in todo:
        if max_letters and stats["letters"] >= max_letters:
            log(f"  letter budget ({max_letters}) used up; {len(todo) - len(done)} notices left for the next run")
            break
        try:
            verdict, row = src.process(it)
        except Exception as ex:  # one bad notice must not stop the check
            log(f"  ! {it.key}: {ex}")
            verdict, row = "letter_failed", None
        stats["letters"] += verdict != "ivd_skipped"
        done.add(it.key)
        if row:
            stats["missing_found"] += 1
            stats["missing_ids"].append(it.key)
            log(f"  {it.date}: missing MRI notice {it.key}{'' if dry_run else ' (inserted)'}")
            if not dry_run:
                st.execute_many([db.insert_sql(row)])
                stats["rows_written"] += 1
        writes.append((it.key, it.date[:7], verdict))

    # vanished: stored rows inside the checked window that the source no longer lists
    listed = {i.key for i in items}
    oldest = min((i.date for i in items if i.date), default=since)
    window = since if src.complete else max(since, oldest)
    for key, d in have.items():
        if d >= window and key not in listed:
            if src.exists:
                try:
                    stats["requests"] += 1
                    if src.exists(key):
                        continue
                except Exception as ex:
                    log(f"  ! existence check {key}: {ex}")
            stats["vanished"].append(key)
    if stats["vanished"]:
        log(f"  {len(stats['vanished'])} stored rows no longer listed by the source (report only): "
            f"{', '.join(stats['vanished'][:10])}")

    # ledger per month: listed notices, stored rows, missing found
    months: dict[str, list[int]] = {}
    for it in items:
        m = months.setdefault(it.date[:7] or "undated", [0, 0, 0])
        m[0] += 1
        m[1] += it.key in have or it.key in stats["missing_ids"]
        m[2] += it.key in stats["missing_ids"]
    pending = {i.date[:7] for i in todo if i.key not in done}
    stats["periods_checked"] = len(months)
    stats["periods_suspect"] = len({i.date[:7] for i in todo})
    stats["periods_verified"] = len(months) - len(pending)
    if not dry_run:
        now = db.now()
        st.execute_many([("INSERT OR REPLACE INTO health_seen VALUES (?,?,?,?,?)",
                          (src.database_name, k, p, v, now)) for k, p, v in writes])
        for p, (n_src, n_db, miss) in months.items():
            _set_ledger(st, src.database_name, p, n_src, n_db, miss, "pending" if p in pending else "ok")
    stats["requests"] += stats["letters"]
    stats["pending"] = len(todo) - len(done)
    _log_run(st, src.database_name, started, dry_run, stats,
             f"since {since}; letters {stats['letters']}; seeded {stats['seeded']}; pending {stats['pending']}; "
             f"vanished {len(stats['vanished'])}")
    return stats


# ---- Swissmedic
def _swissmedic() -> Listed:
    from . import swissmedic_fsn as s

    def listing(since):
        out = {}
        for t in s.SEARCH_TERMS:  # the backfill's keyword search, restricted to the window
            txt = s._get(f"{s.BASE}/export", params={"queryTerm": t, "onlyUpdates": "false", "fromDate": since,
                                                     "sortingProperty": "PUBLICATION_DATE", "direction": "DESC"}
                         ).content.decode("utf-8-sig")
            body = txt.split("\n", 1)[1] if txt.startswith("#") else txt
            for r in csv.DictReader(io.StringIO(body)):
                if r.get("publicationDate") and r.get("swissmedicRef"):
                    ref = r["swissmedicRef"]
                    out[ref] = Item(f"SWISSMEDIC-{ref}", r["publicationDate"][:10], True, {"ref": ref})
        return list(out.values())

    def process(it):
        pub = s.publication(it.entry["ref"])
        if s.is_ivd(pub) and not s.MRI_WORD.search(s.head_text(pub)):
            return "ivd_skipped", None
        text, lang, link = s.letter(pub)
        ok, _ = s.mri_relevant(pub, text)
        return ("stored", s.to_row(pub, text, lang, link)) if ok else ("not_mri", None)

    def exists(key):  # rows found by the monthly 45-day scan need not match a search term
        return s._get(f"{s.BASE}/{key.removeprefix('SWISSMEDIC-')}").status_code == 200

    # all keyword hits count as "obvious": the backfill fetched each of them, so nothing is seeded
    return Listed("swissmedic", s.DATABASE_NAME, listing, process, None, False, exists)


# ---- BfArM (listing shows the newest ~500 notices only)
def _bfarm() -> Listed:
    from . import bfarm_fsn as b

    def listing(since):
        return [Item(f"BFARM-{e['ref']}", e["published"],
                     bool(b.MR_GROUP in e["product_group"] or b.MRI_DEVICE.search(e["title"])
                          or b.MRI_LOCAL.search(e["title"])), e)
                for e in b.listing(date.fromisoformat(since))]

    def process(it):
        e = it.entry
        if "In-vitro-Diagnostik" in e["product_group"] and not b.MRI_WORD.search(e["title"]):
            return "ivd_skipped", None
        text, link = b.letter(e)
        ok, _ = b.mri_relevant(e, text)
        return ("stored", b.to_row(e, text, link)) if ok else ("not_mri", None)

    return Listed("bfarm", b.DATABASE_NAME, listing, process, None, False)


# ---- IGJ (RSS search, up to 20 hits per term)
def _igj() -> Listed:
    from . import igj_fsn as g

    def listing(since):
        items = {}
        for term in g.SEARCH_TERMS:
            for e in g.rss(term):
                ident = "IGJ-" + e["link"].rstrip("/").split("/documenten/")[-1]
                items[ident] = Item(ident, e["published"], bool(g.MRI_WORD.search(e["title"])), e)
        return list(items.values())

    def process(it):
        e = it.entry
        if g.IVD.search(e["title"] + " " + e["summary"]) and not g.MRI_WORD.search(e["title"]):
            return "ivd_skipped", None
        e = g.detail(e)
        text = g.letter(e)
        ok, _ = g.mri_relevant(e, text)
        return ("stored", g.to_row(e, text)) if ok else ("not_mri", None)

    return Listed("igj", g.DATABASE_NAME, listing, process, None, False)


# ---- ANSM (one xls export lists every notice)
def _ansm() -> Listed:
    from . import ansm_fsn as a

    def listing(since):
        return [Item(f"ANSM-{a.slug(n)}", n["created"],
                     bool(a.MRI_TITLE.search(a.head_text(n)) or a.MRI_DEVICE.search(a.head_text(n))), n)
                for n in a.export_rows() if max(n["created"], n["updated"]) >= since]

    def process(it):
        n = it.entry
        ptext, pdfs = a.page(n["url"])
        ltext = a.letters(pdfs)
        ok, _ = a.mri_relevant(n, ptext + "\n" + ltext)
        return ("stored", a.to_row(n, ptext, ltext, pdfs)) if ok else ("not_mri", None)

    return Listed("ansm", a.DATABASE_NAME, listing, process, BACKFILL_CHECKED, True)


# ---- HPRA (monthly summary pages since 2024)
def _hpra() -> Listed:
    from . import hpra_fsn as h

    def listing(since):
        s, t = date.fromisoformat(since), date.today()
        items = []
        for y, m in h.month_pages(max((s.year, s.month), h.FIRST), (t.year, t.month)):
            for n in h.notices(y, m):
                items.append(Item(f"HPRA-{n['month']}-{h.stem(n)}"[:250], h.fsn_date(n)[0] or n["month"] + "-01",
                                  bool(h.MRI_TITLE.search(n["title"]) or h.MRI_DEVICE.search(n["title"])), n))
        return items

    def process(it):
        n = it.entry
        r = h._get(n["pdf"])
        text = h.pdf_text(r.content) if r.status_code == 200 and r.content[:4] == b"%PDF" else ""
        ok, _ = h.mri_relevant(n, text)
        return ("stored", h.to_row(n, text)) if ok else ("not_mri", None)

    return Listed("hpra", h.DATABASE_NAME, listing, process, BACKFILL_CHECKED, True)


LISTED = {"swissmedic": _swissmedic, "bfarm": _bfarm, "igj": _igj, "ansm": _ansm, "hpra": _hpra}


# ===================================================================== fully read sources
def _reconcile(st, dbname: str, found: dict[str, dict | None], dry_run: bool, log, col="incident_id",
               window: str | None = None, build=None) -> dict:
    """found: key -> row (or None when `build` makes the rows of the missing keys)."""
    stats = _new_stats()
    have = _stored(st, dbname, col)
    missing = [k for k in found if k not in have]
    rows = build(missing) if (build and missing) else [found[k] for k in missing]
    rows = [r for r in rows if r]
    stats["missing_found"] = len(rows)
    stats["missing_ids"] = [r["incident_id"] for r in rows][:50]
    if rows and not dry_run:
        st.execute_many([db.insert_sql(r) for r in rows])
        stats["rows_written"] = len(rows)
    stats["vanished"] = [k for k, d in have.items() if k not in found and (not window or d >= window)]
    stats["periods_checked"] = stats["periods_verified"] = 1
    log(f"{dbname}: {len(found)} at the source, {len(have)} in Turso, {len(rows)} missing"
        f"{'' if dry_run or not rows else ' (inserted)'}, {len(stats['vanished'])} only in Turso"
        + (f": {', '.join(stats['vanished'][:10])}" if stats["vanished"] else ""))
    return stats


def _finish(st, dbname, started, dry_run, stats, notes=""):
    from .health import _log_run, _set_ledger
    if not dry_run:
        _set_ledger(st, dbname, "all", stats.get("source_count", 0), stats.get("stored_count", 0),
                    stats["missing_found"])
    _log_run(st, dbname, started, dry_run, stats, notes + f"; vanished {len(stats['vanished'])}")
    return stats


def check_fda_recall(st, dry_run=False, log=print) -> dict:
    from . import fda_recall as f
    started = db.now()
    events = f.collect(log)

    def build(keys):
        cls = f.classes([p["product_res_number"] for k in keys for p in events[k]])
        return [f.to_row(k, events[k], cls) for k in keys]
    s = _reconcile(st, f.DATABASE_NAME, dict.fromkeys(events), dry_run, log, "database_identifier", build=build)
    return _finish(st, f.DATABASE_NAME, started, dry_run, s, f"{len(events)} recall events")


def check_coded(st, dry_run=False, log=print) -> dict:
    from . import coded_incidents as c
    out = {}
    for key, (url, dbname, fn) in c.SOURCES.items():
        started = db.now()
        rows = fn(c._get(url))
        s = _reconcile(st, dbname, {r["incident_id"]: r for r in rows}, dry_run, log)
        out[key] = _finish(st, dbname, started, dry_run, s, f"{len(rows)} MRI rows in the extract")
    return out


def check_pmda(st, dry_run=False, log=print) -> dict:
    from . import pmda_jamder as p
    started = db.now()
    rows = p.collect(log)
    s = _reconcile(st, p.DATABASE_NAME, {r["incident_id"]: r for r in rows}, dry_run, log)
    return _finish(st, p.DATABASE_NAME, started, dry_run, s, f"{len(rows)} MRI cases")


def check_pubmed(st, dry_run=False, log=print) -> dict:
    """The PMID list of the whole query is cheap (1-50 requests), so all years are compared."""
    from . import literature as l
    started = db.now()
    pmids = l.search()
    skipped = []

    def build(keys):
        recs = [r for r in l.fetch(keys, log) if r["pmid"]]
        # the importer reads journal articles only; book chapters (e.g. StatPearls) are not imported
        skipped.extend(sorted(set(keys) - {r["pmid"] for r in recs}))
        oa = l.open_access([r["pmcid"] for r in recs])
        return [l.to_row(r, oa) for r in recs]
    s = _reconcile(st, l.DATABASE_NAME, dict.fromkeys(pmids), dry_run, log, "database_identifier", build=build)
    s["not_importable"] = skipped
    if skipped:
        log(f"  {len(skipped)} PMIDs are not journal articles (book chapters), not imported: {', '.join(skipped)}")
    return _finish(st, l.DATABASE_NAME, started, dry_run, s, f"{len(pmids)} PMIDs match the query; "
                   f"{len(skipped)} not journal articles")


def check_ismrm(st, dry_run=False, log=print) -> dict:
    """The last two annual programmes (an archive does not change after that)."""
    from . import ismrm_abstracts as i
    started, y = db.now(), date.today().year
    years = [y - 1, y]
    rows = [i.to_row(r) for r in i.collect(years, log)]
    found = {r["incident_id"]: r for r in rows}
    s = _reconcile(st, i.DATABASE_NAME, found, dry_run, log, window=f"{y - 1}-01-01")
    return _finish(st, i.DATABASE_NAME, started, dry_run, s, f"years {years}; {len(rows)} safety abstracts")


FULL = {"fda-recall": check_fda_recall, "coded": check_coded, "pmda": check_pmda, "pubmed": check_pubmed,
        "ismrm": check_ismrm}


# ===================================================================== integrity (Turso only, no web)
RECORD_TYPES = ("Incident Report", "Recall / FSN", "Scientific Publication")
DATE_RX = re.compile(r"^\d{4}(-\d\d(-\d\d)?)?$")


def check_integrity(st, dry_run=False, log=print) -> dict:
    """Per database: row count vs last check, empty key fields, unknown record_type, bad or future dates,
    duplicate identifiers, rows outside any known queue state. Report only, never changes a row."""
    from .health import _ledger, _log_run, _set_ledger
    started, today = db.now(), date.today().isoformat()
    last = _ledger(st, "integrity")
    q = st.query(
        "SELECT database_name d, count(*) n,"
        " sum(coalesce(database_identifier,'')='') no_id,"
        " sum(coalesce(record_type,'') NOT IN ('Incident Report','Recall / FSN','Scientific Publication')) bad_type,"
        " sum(coalesce(original_text,'')='') no_text,"
        " sum(coalesce(report_link,'') NOT LIKE 'http%') no_link,"
        " sum(coalesce(mri_incident,'')='') no_state,"
        " sum(date_reported > ?) future,"
        " count(DISTINCT coalesce(database_identifier,'') || '|' || coalesce(date_reported,'')) ids"
        " FROM incidents GROUP BY database_name", (today,))
    bad_dates = {r["d"]: r["n"] for r in st.query(
        "SELECT database_name d, count(*) n FROM incidents WHERE date_reported IS NULL OR NOT ("
        " date_reported GLOB '[12][0-9][0-9][0-9]' OR date_reported GLOB '[12][0-9][0-9][0-9]-[01][0-9]'"
        " OR date_reported GLOB '[12][0-9][0-9][0-9]-[01][0-9]-[0-3][0-9]') GROUP BY database_name")}
    findings, report = [], {}
    for r in q:
        d, n = r["d"] or "(no database_name)", r["n"]
        issues = {k: r[k] for k in ("no_id", "bad_type", "no_text", "no_link", "no_state", "future") if r[k]}
        if bad_dates.get(r["d"]):
            issues["bad_date"] = bad_dates[r["d"]]
        if r["ids"] < n:  # same identifier AND same date (ANSM re-issues one alert number on later notices)
            issues["duplicate_ids"] = n - r["ids"]
        prev = (last.get(d) or {}).get("stored_count")
        if prev and n < prev:
            issues["rows_lost"] = prev - n  # insert-only database: the count must never go down
        report[d] = {"rows": n, **issues}
        if issues:
            findings.append(f"{d}: {issues}")
        if not dry_run:
            _set_ledger(st, "integrity", d, n, n, 0, "ok" if "rows_lost" not in issues else "rows_lost")
    for f in findings:
        log("  integrity: " + f)
    log(f"integrity: {len(q)} databases, {sum(x['rows'] for x in report.values())} rows, "
        f"{len(findings)} with findings")
    stats = _new_stats()
    stats.update(periods_checked=len(q), periods_suspect=len(findings), periods_verified=len(q), report=report)
    _log_run(st, "integrity", started, dry_run, stats, "; ".join(findings)[:2000])
    return stats
