"""Netherlands IGJ "Waarschuwingen van fabrikanten medische hulpmiddelen" (Field Safety Notices)
-> shared `incidents` table.

IGJ's full document list is a JavaScript app behind a signed search API, so this job uses only the
public RSS endpoint, which accepts a search term and returns the 20 best matches:
  https://www.igj.nl/api/rss?query={"filters":[{"field":"information_type","values":["Waarschuwing"],
                                     "type":"all"}],"resultSearchTerm":"<term>"}
Each MRI search term is queried (20 hits each, any year), plus the 20 newest notices without a term,
so a monthly run catches new MRI notices and slowly adds older ones. Not a complete history.

Detail page: /documenten/fsn-<yyyy>/<mm>/<dd>/<slug> -> Fabrikant, Product, Datum FSN, PDF link.

Usage:
  python -m mri_pipeline.igj_fsn                 # monthly run (Turso via env vars)
  python -m mri_pipeline.igj_fsn --dry-run --dump rows.json
"""
from __future__ import annotations

import argparse
import html
import json
import re
import time
from email.utils import parsedate_to_datetime

import requests

from . import db
from .mhra_fsn import pdf_text, MRI_DEVICE, MRI_TEXT, IVD
from .swissmedic_fsn import MRI_LOCAL, MRI_WORD

DATABASE_NAME = "IGJ Field Safety Notices (NL)"
SITE = "https://www.igj.nl"
PAUSE = 1.0
SEARCH_TERMS = ["", "MRI", "MR", "magnetic resonance", "MRT", "MR conditional", "SureScan", "MAGNETOM",
                "Ingenia", "SIGNA", "kernspin", "MR-veilig"]

S = requests.Session()


def _get(url, **kw):
    for attempt in range(4):
        try:
            r = S.get(url, timeout=120, **kw)
            if r.status_code in (429, 500, 502, 503, 504):
                raise IOError(r.status_code)
            time.sleep(PAUSE)
            return r
        except (IOError, requests.RequestException):
            if attempt == 3:
                raise
            time.sleep(5 * (attempt + 1))


def _text(s):
    return re.sub(r"\s+", " ", html.unescape(re.sub(r"<[^>]+>", " ", s or ""))).strip()


def rss(term: str) -> list[dict]:
    q = json.dumps({"filters": [{"field": "information_type", "values": ["Waarschuwing"], "type": "all"}],
                    "resultSearchTerm": term})
    t = _get(f"{SITE}/api/rss", params={"query": q}).text
    out = []
    for it in re.findall(r"<item>(.*?)</item>", t, re.S):
        g = lambda tag: (re.search(rf"<{tag}>(.*?)</{tag}>", it, re.S) or [None, ""])[1]
        link = _text(g("link"))
        if "/documenten/fsn-" not in link:
            continue
        pub = g("pubDate")
        try:  # IGJ dates are midnight Amsterdam time, sent as 23:00 UTC the day before: use the URL date
            m = re.search(r"/fsn-(\d{4})/(\d\d)/(\d\d)/", link)
            pub = f"{m.group(1)}-{m.group(2)}-{m.group(3)}" if m else parsedate_to_datetime(pub).date().isoformat()
        except Exception:
            pub = ""
        out.append({"title": _text(g("title")), "link": link, "summary": _text(g("description")), "published": pub})
    return out


def detail(e: dict) -> dict:
    t = _get(e["link"]).text
    s = _text(t[t.find("<main"):] if "<main" in t else t)
    f = lambda label: (re.search(rf"{label}:\s*(.*?)(?:\s+(?:Product|Datum FSN|Waarschuwing van fabrikant|Fabrikant):|$)", s) or [None, ""])[1].strip()
    pdf = re.search(r'href="([^"]+\.pdf)"', t)
    e = dict(e, manufacturer=f("Fabrikant").rstrip("."), product=f("Product"),
             fsn_date=(re.search(r"Datum FSN:\s*(\d\d-\d\d-\d{4})", s) or [None, ""])[1],
             pdf=html.unescape(pdf.group(1)) if pdf else "")
    if e["pdf"].startswith("/"):
        e["pdf"] = SITE + e["pdf"]
    return e


def letter(e: dict) -> str:
    if not e.get("pdf"):
        return ""
    r = _get(e["pdf"])
    if r.status_code == 200 and r.content[:4] == b"%PDF":
        text = pdf_text(r.content)
        return text if len(text) > 200 else "[PDF is a scan without a text layer]"
    return ""


def mri_relevant(e: dict, text: str) -> tuple[bool, str]:
    head = f"{e['title']} {e.get('product', '')}"
    if MRI_DEVICE.search(head) or MRI_LOCAL.search(head):
        return True, "device/title"
    full = text + " " + e["summary"]
    hits = sum(1 for rx in MRI_TEXT if rx.search(full)) + bool(MRI_LOCAL.search(full))
    words = len(MRI_WORD.findall(full))
    if hits >= 2 or (hits >= 1 and words >= 3):
        return True, f"letter text ({hits} patterns, {words} mentions)"
    return False, ""


def _iso(d: str) -> str | None:
    m = re.match(r"(\d\d)-(\d\d)-(\d{4})", d or "")
    return f"{m.group(3)}-{m.group(2)}-{m.group(1)}" if m else None


def to_row(e: dict, text: str) -> dict:
    A, NS = db.AWAITING, db.NOT_STATED
    ident = e["link"].rstrip("/").split("/documenten/")[-1]  # fsn-2026/12/04/<slug>
    fsn = _iso(e.get("fsn_date"))
    header = "\n".join([f"Title: {e['title']}", f"Manufacturer: {e.get('manufacturer')}", f"Product: {e.get('product')}",
                        f"FSN date: {e.get('fsn_date')}", f"Published by IGJ: {e['published']}",
                        f"IGJ summary: {e['summary']}", f"Page: {e['link']}"])
    row = {
        "incident_id": f"IGJ-{ident}",
        "database_name": DATABASE_NAME,
        "database_identifier": ident,
        "record_type": "Recall / FSN",  # Thomas 2026-12-10: one category for recalls and field safety notices
        "report_link": e["link"],
        "incident_date": fsn or e["published"] or NS,
        "incident_date_source": "Original" if (fsn or e["published"]) else "n/a",
        "date_reported": e["published"] or NS,
        "country": "NL", "country_source": "Original",
        "reported_event_type": "Field Safety Notice",
        "reported_device": e.get("product") or e["title"] or NS,
        "reported_manufacturer": e.get("manufacturer") or NS,
        "device_code": NS,
        "mri_incident": A,
        "involved_device": A, "involved_device_source": "Awaiting LLM",
        "involved_manufacturer": A, "involved_manufacturer_source": "Awaiting LLM",
        "patient_outcome": A, "patient_outcome_source": "Awaiting LLM",
        "original_text": header + "\n\n--- Field Safety Notice letter ---\n" + (text or "[PDF not available]"),
    }
    for c in db.LLM_ONLY:
        row[c] = A
    return row


def run(store=None, dry_run=False, log=print) -> dict:
    items = {}
    for term in SEARCH_TERMS:
        for e in rss(term):
            items.setdefault(e["link"], e)
    log(f"{len(items)} IGJ notices from {len(SEARCH_TERMS)} RSS queries")
    stats, kept, existing = {"notices": len(items), "already_stored": 0, "kept": 0}, [], set()
    if store:
        existing = {r["incident_id"] for r in store.query(
            "SELECT incident_id FROM incidents WHERE database_name=?", (DATABASE_NAME,))}
    for e in items.values():
        ident = "IGJ-" + e["link"].rstrip("/").split("/documenten/")[-1]
        if ident in existing:
            stats["already_stored"] += 1
            continue  # FSN pages don't change; skip re-downloading
        if IVD.search(e["title"] + " " + e["summary"]) and not MRI_WORD.search(e["title"]):
            continue
        try:
            e = detail(e)
            text = letter(e)
        except Exception as ex:
            log(f"  ! {e['link']}: {ex}", flush=True)
            continue
        ok, why = mri_relevant(e, text)
        if not ok:
            continue
        kept.append(to_row(e, text))
        stats["kept"] += 1
        log(f"  MRI: {e['published']} {e['title'][:90]} ({why})", flush=True)
    if store and not dry_run and kept:
        store.execute_many([db.upsert_sql(r) for r in kept])
    stats["rows"] = kept
    return stats


def main(argv=None):
    ap = argparse.ArgumentParser()
    ap.add_argument("--local")
    ap.add_argument("--dry-run", action="store_true")
    ap.add_argument("--dump")
    a = ap.parse_args(argv)
    store = None
    if not a.dry_run or a.local:
        from .store import connect
        store = connect(a.local)
    st = run(store, a.dry_run)
    if a.dump:
        json.dump(st["rows"], open(a.dump, "w"), indent=1, ensure_ascii=False)
    print(json.dumps({k: v for k, v in st.items() if k != "rows"}))


if __name__ == "__main__":
    main()
