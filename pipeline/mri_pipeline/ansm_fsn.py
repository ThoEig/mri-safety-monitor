"""France ANSM "Informations de sécurité" (medical devices) -> shared `incidents` table (record_type FSN).

Source: ansm.sante.fr (robots.txt allows all; plain requests work).
  * Export: GET /informations-de-securite/?safety_news_filter[healthProducts][]=19&safety_news_filter[export]=
        -> .xls of ALL medical-device notices (product 19 = Dispositifs médicaux; IVDs are a separate
        product and are not included). ~5,500 rows since 2018 (+ a few older). Columns: Titre,
        Date de création, Date de mise à jour, Type, Domaine(s) médical(aux), Chapeau introductif
        ("Information n° R2608457 destinée aux ..."), URL de la page.
        The file is a slightly broken BIFF .xls: xlrd needs ignore_workbook_corruption=True.
  * Notice page: short text + link to the manufacturer's letter PDF under /uploads/<yyyy>/<mm>/<dd>/...pdf
  * Title format: "<device type> – <device> – <manufacturer>"

MRI filter: title/intro keywords first; otherwise the letter text is checked with the same patterns as
the MHRA job (so implants whose MR labelling changed are found too). Only MRI-relevant notices are stored.

Usage:
  python -m mri_pipeline.ansm_fsn --since 2026-11-01            # monthly run (Turso via env vars)
  python -m mri_pipeline.ansm_fsn --backfill                     # whole history (~2 requests/notice, hours)
  python -m mri_pipeline.ansm_fsn --backfill --from-year 2018 --to-year 2019   # in chunks
  python -m mri_pipeline.ansm_fsn --since 2026-09-01 --dry-run --dump rows.json
"""
from __future__ import annotations

import argparse
import html
import json
import re
import time
from datetime import date, timedelta
from urllib.parse import urljoin

import requests

from . import db
from .mhra_fsn import pdf_text, MRI_DEVICE, MRI_TEXT
from .swissmedic_fsn import MRI_LOCAL, MRI_WORD

DATABASE_NAME = "ANSM Informations de sécurité (FR)"
SITE = "https://ansm.sante.fr"
EXPORT = (SITE + "/informations-de-securite/?safety_news_filter%5BhealthProducts%5D%5B%5D=19"
          "&safety_news_filter%5Bexport%5D=")
PAUSE = 0.7
_I = re.IGNORECASE
# French title words that mark an MRI notice on their own (scanner, MR accessory, MR-conditional implant)
MRI_TITLE = re.compile(r"\bIRM\b|\bMRI\b|r[ée]sonn?ance magn[ée]tique|\bMR[- ]?condition\w*|MAGNETOM|SureScan|"
                       r"\bSigna\b|Ingenia|Achieva|Vantage (?:Galan|Orian|Titan|Elan|Fortian)|\bRM\b", _I)
R_NUMBER = re.compile(r"\bR\d{7}\b")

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
def export_rows() -> list[dict]:
    import xlrd
    r = _get(EXPORT)
    r.raise_for_status()
    bk = xlrd.open_workbook(file_contents=r.content, ignore_workbook_corruption=True)
    sh = bk.sheet_by_index(0)
    head = [str(h).strip() for h in sh.row_values(0)]
    out = []
    for i in range(1, sh.nrows):
        d = {h: str(v).strip() for h, v in zip(head, sh.row_values(i))}
        out.append({
            "title": d.get("Titre", ""),
            "created": d.get("Date de création", "")[:10],
            "updated": d.get("Date de mise à jour", "")[:10],
            "type": d.get("Type", ""),
            "domain": d.get("Domaine(s) médical(aux)", ""),
            "intro": d.get("Chapeau introductif", ""),
            "url": d.get("URL de la page", ""),
            "alert_no": d.get("Numéro d'identification d'alerte", ""),
        })
    return [x for x in out if x["url"]]


# ---------------------------------------------------------------- notice page + letter
def page(url: str) -> tuple[str, list[str]]:
    """(page text, letter PDF urls) of one notice page."""
    s = _get(url).text
    k = s.find("<h1")
    end = s.find("Qui sommes-nous", k)
    seg = s[k:end if end > k else k + 20000]
    pdfs = list(dict.fromkeys(urljoin(SITE, html.unescape(h)) for h in re.findall(r'href="([^"]+\.pdf)"', seg, _I)))
    t = re.sub(r"<script.*?</script>|<style.*?</style>|<svg.*?</svg>", "", seg, flags=re.S)
    t = html.unescape(re.sub(r"<[^>]+>", "\n", t))
    t = "\n".join(l.strip() for l in t.splitlines() if l.strip() and l.strip() not in ("A+", "A-", "-"))
    return t, pdfs


def letters(pdfs: list[str]) -> str:
    parts = []
    for u in pdfs[:4]:
        r = _get(u)
        if r.status_code == 200 and r.content[:4] == b"%PDF":
            parts.append(f"[{u.rsplit('/', 1)[-1]}]\n{pdf_text(r.content)}")
    return "\n\n".join(parts)


# ---------------------------------------------------------------- MRI filter
def head_text(n: dict) -> str:
    return f"{n['title']} {n['intro']}"


def mri_relevant(n: dict, text: str) -> tuple[bool, str]:
    head = head_text(n)
    if MRI_TITLE.search(head) or MRI_DEVICE.search(head):
        return True, "title/intro"
    hits = sum(1 for rx in MRI_TEXT if rx.search(text)) + bool(MRI_LOCAL.search(text))
    words = len(MRI_WORD.findall(text))
    if hits >= 2 or (hits >= 1 and words >= 3):
        return True, f"letter text ({hits} patterns, {words} mentions)"
    return False, ""


# ---------------------------------------------------------------- rows
def slug(n: dict) -> str:
    return n["url"].rstrip("/").rsplit("/", 1)[-1]


def split_title(title: str) -> tuple[str, str]:
    """'IRM – Signa Premier – GE Healthcare' -> (device 'IRM – Signa Premier', manufacturer 'GE Healthcare')."""
    parts = [p.strip() for p in re.split(r"\s+[–—-]\s+", title) if p.strip()]
    if len(parts) >= 2:
        return " – ".join(parts[:-1]), parts[-1]
    return title, ""


def to_row(n: dict, page_text: str, letter_text: str, pdfs: list[str]) -> dict:
    A, NS = db.AWAITING, db.NOT_STATED
    rno = (R_NUMBER.search(n["intro"]) or R_NUMBER.search(page_text))
    rno = rno.group(0) if rno else ""
    device, maker = split_title(n["title"])
    header = "\n".join([
        f"ANSM notice: {n['title']}",
        f"ANSM registration no.: {rno or 'not stated'}",
        f"Type: {n['type']}  Medical domain: {n['domain']}",
        f"Published: {n['created']}  Updated: {n['updated']}",
        f"Page: {n['url']}",
        *(f"Letter: {u}" for u in pdfs),
    ])
    row = {
        "incident_id": f"ANSM-{slug(n)}",
        "database_name": DATABASE_NAME,
        "database_identifier": rno or slug(n),
        "record_type": "Recall / FSN",  # ANSM type (recall etc.) kept in reported_event_type
        "report_link": n["url"],
        # ANSM states the publication date, not the letter date
        "incident_date": n["created"] or NS,
        "incident_date_source": "Original" if n["created"] else "n/a",
        "date_reported": n["created"] or NS,
        "country": "FR", "country_source": "Original",
        "reported_event_type": n["type"].capitalize() or NS,
        "reported_device": device or NS,
        "reported_manufacturer": maker or NS,
        "device_code": NS,
        "mri_incident": A,
        "involved_device": A, "involved_device_source": "Awaiting LLM",
        "involved_manufacturer": A, "involved_manufacturer_source": "Awaiting LLM",
        "patient_outcome": A, "patient_outcome_source": "Awaiting LLM",
        "original_text": header + "\n\n--- ANSM page ---\n" + page_text +
                         "\n\n--- Manufacturer letter ---\n" + (letter_text or "[PDF not available]"),
    }
    for c in db.LLM_ONLY:
        row[c] = A
    return row


# ---------------------------------------------------------------- job
def run(notices: list[dict], store=None, dry_run=False, log=print) -> dict:
    stats, kept, written = {"notices": len(notices), "already_stored": 0, "with_text": 0, "kept": 0}, [], 0
    existing = set()
    if store:
        existing = {r["incident_id"] for r in store.query(
            "SELECT incident_id FROM incidents WHERE database_name=?", (DATABASE_NAME,))}
    for i, n in enumerate(notices, 1):
        if f"ANSM-{slug(n)}" in existing:  # insert-only: nothing to do
            stats["already_stored"] += 1
            continue
        try:
            ptext, pdfs = page(n["url"])
            ltext = letters(pdfs)
        except Exception as ex:  # one bad record must not stop the run
            log(f"  ! {n['url']}: {ex}", flush=True)
            continue
        stats["with_text"] += bool(ltext.strip())
        ok, why = mri_relevant(n, ptext + "\n" + ltext)
        if ok:
            kept.append(to_row(n, ptext, ltext, pdfs))
            stats["kept"] += 1
            log(f"  MRI: {n['created']} {n['title'][:90]} ({why})", flush=True)
        if store and not dry_run and len(kept) - written >= 10:
            store.execute_many([db.insert_sql(r) for r in kept[written:]])
            written = len(kept)
        if i % 100 == 0:
            log(f"  ... {i}/{len(notices)} checked, {stats['kept']} kept", flush=True)
    if store and not dry_run and len(kept) > written:
        store.execute_many([db.insert_sql(r) for r in kept[written:]])
    stats["rows"] = kept
    return stats


def main(argv=None):
    ap = argparse.ArgumentParser()
    ap.add_argument("--since", help="ISO date; default 45 days back (monthly run)")
    ap.add_argument("--backfill", action="store_true", help="whole history")
    ap.add_argument("--from-year", type=int)
    ap.add_argument("--to-year", type=int)
    ap.add_argument("--title-only", action="store_true", help="skip letter download for non-matching titles")
    ap.add_argument("--local", help="SQLite file instead of Turso")
    ap.add_argument("--dry-run", action="store_true")
    ap.add_argument("--limit", type=int)
    ap.add_argument("--dump", help="write kept rows as JSON here")
    a = ap.parse_args(argv)
    notices = export_rows()
    if not a.backfill:
        since = (date.fromisoformat(a.since) if a.since else date.today() - timedelta(days=45)).isoformat()
        notices = [n for n in notices if max(n["created"], n["updated"]) >= since]
    if a.from_year:
        notices = [n for n in notices if n["created"][:4] >= str(a.from_year)]
    if a.to_year:
        notices = [n for n in notices if n["created"][:4] <= str(a.to_year)]
    if a.title_only:
        notices = [n for n in notices if MRI_TITLE.search(head_text(n)) or MRI_DEVICE.search(head_text(n))]
    notices.sort(key=lambda n: n["created"])
    if a.limit:
        notices = notices[:a.limit]
    print(f"{len(notices)} ANSM notices to check", flush=True)
    store = None
    if not a.dry_run or a.local:
        from .store import connect
        store = connect(a.local)
        if a.local:
            store.query(db.SCHEMA.split(";")[0])
    st = run(notices, store, a.dry_run)
    if a.dump:
        json.dump(st["rows"], open(a.dump, "w"), indent=1, ensure_ascii=False)
    print(json.dumps({k: v for k, v in st.items() if k != "rows"}))


if __name__ == "__main__":
    main()
