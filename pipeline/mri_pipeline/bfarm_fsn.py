"""Germany BfArM "Maßnahmen von Herstellern" (Field Safety Notices) -> shared `incidents` table.

Forward-only monthly feed (Thomas, 2026-12-09): BfArM's archive search (Expertensuche) answers 403 to
scripts, so only the public listing is used. It shows the ~500 most recent notices (10 pages x 50,
about 8 months), which is plenty for a monthly run.

  * Listing:  /DE/Medizinprodukte/Aufgaben/Risikobewertung-und-Forschung/Massnahmen-von-Herstellern/_node.html
              ?gtp=964800_list%253D<page>   -> date, title ("... zu <device> von <manufacturer>"),
              Produktgruppe, Referenznummer, detail link
  * Letter:   /SharedDocs/Kundeninfos/{EN,DE}/<group>/<year>/<ref>_kundeninfo_{en,de}.pdf?__blob=publicationFile
              (English copy used when BfArM has one)

Only notices that pass the MRI keyword filter are stored; the daily LLM run does the rest.

Usage:
  python -m mri_pipeline.bfarm_fsn --since 2026-11-01            # monthly run (Turso via env vars)
  python -m mri_pipeline.bfarm_fsn --since 2026-06-01 --dry-run --dump rows.json
"""
from __future__ import annotations

import argparse
import html
import json
import re
import time
from datetime import date, timedelta

import requests

from . import db
from .mhra_fsn import pdf_text
from .swissmedic_fsn import MRI_LOCAL, MRI_WORD
from .mhra_fsn import MRI_DEVICE, MRI_TEXT

DATABASE_NAME = "BfArM Field Safety Notices (DE)"
SITE = "https://www.bfarm.de"
LISTING = SITE + "/DE/Medizinprodukte/Aufgaben/Risikobewertung-und-Forschung/Massnahmen-von-Herstellern/_node.html"
PAUSE = 1.0
MR_GROUP = "MR-Tomographie"  # Produktgruppe "Elektro-Magnetische Felder - Geräte für die MR-Tomographie"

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


_ROW = re.compile(r'<tr>\s*<td>\s*(\d\d)\.(\d\d)\.(\d{4})\s*</td>\s*<td>\s*<a href="(https://www\.bfarm\.de/SharedDocs/'
                  r'Kundeninfos/DE/(\d+)/(\d{4})/([^"?]+)_kundeninfo_de\.html)[^"]*"[^>]*>(.*?)</a>(.*?)</td>', re.S)


def _text(s):
    return re.sub(r"\s+", " ", html.unescape(re.sub(r"<[^>]+>", " ", s))).strip()


def listing(since: date) -> list[dict]:
    out = []
    for page in range(1, 11):
        t = _get(LISTING, params={"gtp": "964800_list%3D" + str(page)}).text
        rows = _ROW.findall(t)
        for d, m, y, link, grp, yr, slug, title, rest in rows:
            pub = f"{y}-{m}-{d}"
            if pub < since.isoformat():
                continue
            rest_t = _text(rest)
            g = re.search(r"Produktgruppe (.*?)(?: Referenznummer|$)", rest_t)
            ref = re.search(r"Referenznummer (\S+)", rest_t)
            title = _text(title)
            tm = re.match(r"(?:Dringende )?(?:Sicherheitsinformation|Kundeninformation|Rückruf)\w* (?:zu|für|of) (.*) von (.*)$", title)
            out.append({"published": pub, "link": link.split("?")[0], "group_no": grp, "year": yr, "slug": slug,
                        "title": title, "product_group": g.group(1).strip() if g else "",
                        "ref": ref.group(1) if ref else slug.replace("-", "/"),
                        "device": tm.group(1).strip() if tm else title,
                        "manufacturer": tm.group(2).strip() if tm else ""})
        if not rows or min(f"{y}-{m}-{d}" for d, m, y, *_ in rows) < since.isoformat():
            break
    return list({e["link"]: e for e in out}.values())


def letter(e: dict) -> tuple[str, str]:
    """English copy if it has a text layer, else the German one. Scanned letters have no text (no OCR)."""
    first = None
    for lang in ("en", "de"):
        url = f"{SITE}/SharedDocs/Kundeninfos/{lang.upper()}/{e['group_no']}/{e['year']}/{e['slug']}_kundeninfo_{lang}.pdf?__blob=publicationFile"
        r = _get(url)
        if r.status_code == 200 and r.content[:4] == b"%PDF":
            text = pdf_text(r.content)
            if len(text) > 200:
                return text, url
            first = first or url
    return ("[PDF is a scan without a text layer]", first) if first else ("", e["link"])


def mri_relevant(e: dict, text: str) -> tuple[bool, str]:
    head = f"{e['title']} {e['product_group']}"
    if MR_GROUP in e["product_group"] or MRI_DEVICE.search(head) or MRI_LOCAL.search(head):
        return True, "device/product group"
    hits = sum(1 for rx in MRI_TEXT if rx.search(text)) + bool(MRI_LOCAL.search(text))
    words = len(MRI_WORD.findall(text))
    if hits >= 2 or (hits >= 1 and words >= 3):
        return True, f"letter text ({hits} patterns, {words} mentions)"
    return False, ""


def to_row(e: dict, text: str, link: str) -> dict:
    A, NS = db.AWAITING, db.NOT_STATED
    header = "\n".join([f"Title: {e['title']}", f"Published by BfArM: {e['published']}",
                        f"Produktgruppe: {e['product_group']}", f"BfArM reference: {e['ref']}", f"Page: {e['link']}"])
    row = {
        "incident_id": f"BFARM-{e['ref']}",
        "database_name": DATABASE_NAME,
        "database_identifier": e["ref"],
        "record_type": "Recall / FSN",  # Thomas 2026-12-10: one category for recalls and field safety notices
        "report_link": e["link"],
        "incident_date": e["published"], "incident_date_source": "Original",  # BfArM publication date
        "date_reported": e["published"],
        "country": "DE", "country_source": "Original",
        "reported_event_type": e["title"].split(" zu ")[0] if " zu " in e["title"] else "Field Safety Notice",
        "reported_device": e["device"] or NS,
        "reported_manufacturer": e["manufacturer"] or NS,
        "device_code": e["product_group"] or NS,
        "mri_incident": A,
        "involved_device": A, "involved_device_source": "Awaiting LLM",
        "involved_manufacturer": A, "involved_manufacturer_source": "Awaiting LLM",
        "patient_outcome": A, "patient_outcome_source": "Awaiting LLM",
        "original_text": header + "\n\n--- Field Safety Notice letter ---\n" + (text or "[PDF not available]"),
    }
    for c in db.LLM_ONLY:
        row[c] = A
    return row


def run(since: date, store=None, dry_run=False, log=print) -> dict:
    entries = listing(since)
    log(f"{len(entries)} BfArM notices since {since}")
    stats, kept = {"notices": len(entries), "ivd_skipped": 0, "with_text": 0, "kept": 0}, []
    existing = set()
    if store:
        existing = {r["incident_id"] for r in store.query(
            "SELECT incident_id FROM incidents WHERE database_name=?", (DATABASE_NAME,))}
    for e in entries:
        if "In-vitro-Diagnostik" in e["product_group"] and not MRI_WORD.search(e["title"]):
            stats["ivd_skipped"] += 1
            continue
        try:
            text, link = letter(e)
        except Exception as ex:
            log(f"  ! {e['ref']}: {ex}", flush=True)
            text, link = "", e["link"]
        stats["with_text"] += bool(text)
        ok, why = mri_relevant(e, text)
        if not ok:
            continue
        row = to_row(e, text, link)
        if row["incident_id"] in existing:
            row = db.strip_llm_owned(row)
        kept.append(row)
        stats["kept"] += 1
        log(f"  MRI: {e['published']} {e['ref']} {e['title'][:90]} ({why})", flush=True)
    if store and not dry_run and kept:
        store.execute_many([db.upsert_sql(r) for r in kept])
    stats["rows"] = kept
    return stats


def main(argv=None):
    ap = argparse.ArgumentParser()
    ap.add_argument("--since", help="ISO date; default 45 days back")
    ap.add_argument("--local", help="SQLite file instead of Turso")
    ap.add_argument("--dry-run", action="store_true")
    ap.add_argument("--dump")
    a = ap.parse_args(argv)
    since = date.fromisoformat(a.since) if a.since else date.today() - timedelta(days=45)
    store = None
    if not a.dry_run or a.local:
        from .store import connect
        store = connect(a.local)
    st = run(since, store, a.dry_run)
    if a.dump:
        json.dump(st["rows"], open(a.dump, "w"), indent=1, ensure_ascii=False)
    print(json.dumps({k: v for k, v in st.items() if k != "rows"}))


if __name__ == "__main__":
    main()
