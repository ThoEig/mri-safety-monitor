"""Ireland HPRA monthly "Summary of Field Safety Notices" -> shared `incidents` table (record_type FSN).

Source (robots.txt allows; plain requests work):
  * Monthly page: www.hpra.ie/safety-information/safety-notices/article/summary-of-field-safety-notices-<month>-<year>
        exists from January 2024 (earlier months 404), published ~2 weeks after month end, 20-60 FSNs each.
        Every FSN is an <a class="download-link"> with title
        "<product> - <manufacturer> - Field Safety Notice - <date> - <action>" and a dd/mm/yyyy date.
  * Letter PDF on assets.hpra.ie (host must be allowed in the cloud environment).

MRI filter: title keywords first, otherwise letter text (same patterns as the MHRA job). IVD notices are
not skipped by title (HPRA does not flag them) but rarely pass the MRI filter. Only MRI-relevant notices are stored.

Usage:
  python -m mri_pipeline.hpra_fsn                         # monthly run: the last 3 monthly pages
  python -m mri_pipeline.hpra_fsn --from 2024-01          # backfill from a month
  python -m mri_pipeline.hpra_fsn --from 2026-09 --dry-run --dump rows.json
"""
from __future__ import annotations

import argparse
import html
import json
import re
import time
from datetime import date

import requests

from . import db
from .mhra_fsn import pdf_text, MRI_DEVICE, MRI_TEXT
from .swissmedic_fsn import MRI_WORD

DATABASE_NAME = "HPRA Field Safety Notices (IE)"
PAGE = "https://www.hpra.ie/safety-information/safety-notices/article/summary-of-field-safety-notices-{m}-{y}"
FIRST = (2024, 1)
PAUSE = 0.7
MONTHS = ["january", "february", "march", "april", "may", "june", "july", "august", "september",
          "october", "november", "december"]
_I = re.IGNORECASE
MRI_TITLE = re.compile(r"\bMRI?\b|magnetic resonance|MAGNETOM|SureScan|\bSigna\b|Ingenia|Achieva|"
                       r"Vantage (?:Galan|Orian|Titan|Elan|Fortian)|MR[- ]?condition\w*", _I)

_session = requests.Session()


def _get(url: str) -> requests.Response:
    for attempt in range(4):
        try:
            r = _session.get(url, timeout=120)
            if r.status_code not in (429, 500, 502, 503, 504):
                time.sleep(PAUSE)
                return r
        except requests.RequestException:
            if attempt == 3:
                raise
        time.sleep(5 * (attempt + 1))
    return r


# ---------------------------------------------------------------- index
def month_pages(start: tuple[int, int], end: tuple[int, int]) -> list[tuple[int, int]]:
    y, m, out = *start, []
    while (y, m) <= end:
        out.append((y, m))
        y, m = (y + 1, 1) if m == 12 else (y, m + 1)
    return out


def notices(y: int, m: int) -> list[dict]:
    url = PAGE.format(m=MONTHS[m - 1], y=y)
    r = _get(url)
    if r.status_code == 404:
        return []
    r.raise_for_status()
    out = []
    for a in re.finditer(r'<a href="(https://assets\.hpra\.ie/[^"]+)"[^>]*download-link[^>]*>(.*?)</a>', r.text, re.S):
        title = re.search(r'<span class="title">(.*?)</span>', a.group(2), re.S)
        title = html.unescape(re.sub(r"\s+", " ", re.sub(r"<[^>]+>", "", title.group(1)))).strip() if title else ""
        d = re.search(r"(\d{2})/(\d{2})/(\d{4})", re.sub(r"<[^>]+>", " ", a.group(2)))
        link = html.unescape(a.group(1))
        out.append({"title": title, "pdf": link, "summary_page": url, "month": f"{y}-{m:02d}",
                    "date": f"{d.group(3)}-{d.group(2)}-{d.group(1)}" if d else ""})
    return out


# ---------------------------------------------------------------- rows
def stem(n: dict) -> str:
    return n["pdf"].split("?")[0].rsplit("/", 1)[-1].removesuffix(".pdf")


def split_title(t: str) -> tuple[str, str, str]:
    """'<product> - <manufacturer> - Field Safety Notice - <date> - <action>' -> (product, manufacturer, action)."""
    if not re.search(r"Field Safety Notice", t, _I) and "_" in t:
        # 2024 pages use "<product>_<manufacturer>_<action>"
        parts = [p.strip() for p in t.split("_")]
        return parts[0], (parts[1] if len(parts) > 1 else ""), " ".join(parts[2:])
    k = re.search(r"\s-\s*Field Safety Notice\s*-?", t, _I)
    head, tail = (t[:k.start()], t[k.end():]) if k else (t, "")
    parts = [p.strip() for p in re.split(r"\s+-\s+", head) if p.strip()]
    product, maker = (" - ".join(parts[:-1]), parts[-1]) if len(parts) >= 2 else (head.strip(), "")
    action = re.sub(r"^\s*\d{0,2}\s*[A-Za-z]+\s+\d{4}\s*-?\s*", "", tail).strip(" -")
    return product, maker, action


TITLE_DATE = re.compile(r"\b(\d{1,2})(?:st|nd|rd|th)?\s+(" + "|".join(MONTHS) + r")\s+(\d{4})\b", _I)


def fsn_date(n: dict) -> tuple[str, str]:
    """(date, note). The date in the title is the FSN date. The page's dd/mm/yyyy is the upload date:
    for the 2024 pages it is the Feb 2025 site migration, so it is used only when it falls near the
    summary month; otherwise the summary month's first day is used."""
    m = TITLE_DATE.search(n["title"])
    if m:
        return f"{m.group(3)}-{MONTHS.index(m.group(2).lower()) + 1:02d}-{int(m.group(1)):02d}", "FSN date from title"
    y, mo = map(int, n["month"].split("-"))
    if n["date"]:
        d = date.fromisoformat(n["date"])
        if abs((d - date(y, mo, 15)).days) <= 75:
            return n["date"], "date listed by HPRA"
    return f"{n['month']}-01", "month of the HPRA summary (no exact date)"


def mri_relevant(n: dict, text: str) -> tuple[bool, str]:
    if MRI_TITLE.search(n["title"]) or MRI_DEVICE.search(n["title"]):
        return True, "title"
    hits = sum(1 for rx in MRI_TEXT if rx.search(text))
    words = len(MRI_WORD.findall(text))
    if hits >= 2 or (hits >= 1 and words >= 3):
        return True, f"letter text ({hits} patterns, {words} mentions)"
    return False, ""


def to_row(n: dict, text: str) -> dict:
    A, NS = db.AWAITING, db.NOT_STATED
    product, maker, action = split_title(n["title"])
    header = "\n".join([
        f"HPRA notice: {n['title']}",
        f"Listed in: {n['summary_page']}",
        f"Date: {fsn_date(n)[0]} ({fsn_date(n)[1]}); HPRA upload date {n['date'] or 'not stated'}",
        f"Letter: {n['pdf']}",
    ])
    return {
        "incident_id": f"HPRA-{n['month']}-{stem(n)}"[:250],
        "database_name": DATABASE_NAME,
        "database_identifier": stem(n),
        "record_type": "Recall / FSN",  # Thomas 2026-12-10: one category for recalls and field safety notices
        "report_link": n["pdf"],
        "incident_date": fsn_date(n)[0],  # see fsn_date()
        "incident_date_source": "Original",
        "date_reported": fsn_date(n)[0],
        "country": "IE", "country_source": "Original",
        "reported_event_type": ("Field Safety Notice - " + action) if action else "Field Safety Notice",
        "reported_device": product or NS,
        "reported_manufacturer": maker or NS,
        "device_code": NS,
        "mri_incident": A,
        "involved_device": A, "involved_device_source": "Awaiting LLM",
        "involved_manufacturer": A, "involved_manufacturer_source": "Awaiting LLM",
        "patient_outcome": A, "patient_outcome_source": "Awaiting LLM",
        "original_text": header + "\n\n--- Field Safety Notice letter ---\n" + (text or "[PDF not available]"),
        **{c: A for c in db.LLM_ONLY},
    }


# ---------------------------------------------------------------- job
def run(items: list[dict], store=None, dry_run=False, log=print) -> dict:
    stats, kept, written = {"notices": len(items), "already_stored": 0, "with_text": 0, "kept": 0}, [], 0
    existing = set()
    if store:
        existing = {r["incident_id"] for r in store.query(
            "SELECT incident_id FROM incidents WHERE database_name=?", (DATABASE_NAME,))}
    for i, n in enumerate(items, 1):
        if f"HPRA-{n['month']}-{stem(n)}"[:250] in existing:
            stats["already_stored"] += 1
            continue
        try:
            r = _get(n["pdf"])
            text = pdf_text(r.content) if r.status_code == 200 and r.content[:4] == b"%PDF" else ""
        except Exception as ex:
            log(f"  ! {n['pdf']}: {ex}", flush=True)
            continue
        stats["with_text"] += bool(text.strip())
        ok, why = mri_relevant(n, text)
        if ok:
            kept.append(to_row(n, text))
            stats["kept"] += 1
            log(f"  MRI: {n['date']} {n['title'][:100]} ({why})", flush=True)
        if store and not dry_run and len(kept) - written >= 10:
            store.execute_many([db.insert_sql(x) for x in kept[written:]])
            written = len(kept)
        if i % 100 == 0:
            log(f"  ... {i}/{len(items)} checked, {stats['kept']} kept", flush=True)
    if store and not dry_run and len(kept) > written:
        store.execute_many([db.insert_sql(x) for x in kept[written:]])
    stats["rows"] = kept
    return stats


def main(argv=None):
    ap = argparse.ArgumentParser()
    ap.add_argument("--from", dest="start", help="YYYY-MM; default: 3 months back (monthly run)")
    ap.add_argument("--to", dest="end", help="YYYY-MM; default: this month")
    ap.add_argument("--local", help="SQLite file instead of Turso")
    ap.add_argument("--dry-run", action="store_true")
    ap.add_argument("--limit", type=int)
    ap.add_argument("--dump", help="write kept rows as JSON here")
    a = ap.parse_args(argv)
    today = date.today()
    end = tuple(map(int, a.end.split("-"))) if a.end else (today.year, today.month)
    if a.start:
        start = tuple(map(int, a.start.split("-")))
    else:
        y, m = today.year, today.month - 3
        start = (y - 1, m + 12) if m < 1 else (y, m)
    start = max(start, FIRST)
    items = []
    for y, m in month_pages(start, end):
        got = notices(y, m)
        print(f"{y}-{m:02d}: {len(got)} notices", flush=True)
        items += got
    if a.limit:
        items = items[:a.limit]
    store = None
    if not a.dry_run or a.local:
        from .store import connect
        store = connect(a.local)
        if a.local:
            store.query(db.SCHEMA.split(";")[0])
    st = run(items, store, a.dry_run)
    if a.dump:
        json.dump(st["rows"], open(a.dump, "w"), indent=1, ensure_ascii=False)
    print(json.dumps({k: v for k, v in st.items() if k != "rows"}))


if __name__ == "__main__":
    main()
