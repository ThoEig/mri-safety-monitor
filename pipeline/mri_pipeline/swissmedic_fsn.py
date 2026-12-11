"""Swissmedic FSCA list (Switzerland/Liechtenstein) -> shared `incidents` table (record_type 'Field Safety Notice').

Source: Swissmedic's public FSCA publication service, fsca.swissmedic.ch/mep (no key, plain GET):
  * GET /mep/api/publications?pageNumber=N&sortingProperty=PUBLICATION_DATE&direction=DESC
        10 FSCAs per page (page size is fixed), ~11,200 since Sept 2005.
  * GET /mep/api/publications/<ref>                 one FSCA: manufacturer, devices[], documents[]
  * GET /mep/api/publications/<ref>/documents/<n>   the manufacturer's letter (PDF), one per language
  * GET /mep/api/publications/export?queryTerm=..   CSV, one row per device; used to find MRI candidates
        across the whole history without paging through all 1,100+ pages.

Only notices that pass the MRI keyword filter are stored (same rule as the MHRA job); the daily LLM
run then decides mri_incident Yes/No and fills the analysis fields.

Usage:
  python -m mri_pipeline.swissmedic_fsn --since 2026-11-01            # monthly run (Turso via env vars)
  python -m mri_pipeline.swissmedic_fsn --backfill --local x.sqlite   # whole history via keyword search
  python -m mri_pipeline.swissmedic_fsn --since 2026-09-01 --dry-run --dump rows.json
"""
from __future__ import annotations

import argparse
import csv
import io
import json
import re
import time
from datetime import date, timedelta

import subprocess
from urllib.parse import urlencode

from . import db
from .mhra_fsn import pdf_text, MRI_TEXT, MRI_DEVICE, IVD

DATABASE_NAME = "Swissmedic FSCA list (CH)"
BASE = "https://fsca.swissmedic.ch/mep/api/publications"
PAUSE = 0.4  # seconds between requests
LANG_ORDER = ["EN", "DE", "FR", "IT"]
# keyword searches that find the MRI candidates in the whole history (backfill)
SEARCH_TERMS = ["MRI", "magnetic resonance", "MAGNETOM", "MR conditional", "SureScan", "Magnetresonanz",
                "IRM", "MRT", "risonanza magnetica", "MR scanner", "Ingenia", "SIGNA"]

class _Resp:
    def __init__(self, status_code: int, content: bytes):
        self.status_code, self.content = status_code, content

    def json(self):
        return json.loads(self.content)


def _get(url, params=None):
    """GET via the curl binary: the site's firewall answers 403 to Python HTTP clients, plain curl is
    accepted. Returns an object with status_code, content and json()."""
    if params:
        url = url + "?" + urlencode(params)
    for attempt in range(4):
        p = subprocess.run(["curl", "-s", "-m", "120", "-w", "\n%{http_code}", url], capture_output=True)
        body, _, code = p.stdout.rpartition(b"\n")
        status = int(code or 0)
        if p.returncode == 0 and status not in (0, 429, 500, 502, 503, 504):
            time.sleep(PAUSE)
            return _Resp(status, body)
        if attempt == 3:
            raise IOError(f"GET {url} failed: curl exit {p.returncode}, HTTP {status}")
        time.sleep(5 * (attempt + 1))


# ---------------------------------------------------------------- index
def recent_refs(since: date) -> list[str]:
    """All FSCAs published (or updated) since `since`, newest first."""
    out, p = [], 0
    while True:
        d = _get(BASE, params={"pageNumber": p, "sortingProperty": "PUBLICATION_DATE", "direction": "DESC"}).json()
        for x in d["content"]:
            if max(x["publikationsDatum"] or "", x.get("statusDatum") or "") >= since.isoformat():
                out.append(x["swissmedicRef"])
        if d.get("last") or not d["content"] or (d["content"][-1].get("statusDatum") or "") < since.isoformat():
            # the list is ordered by status date (last publication or update), newest first
            return list(dict.fromkeys(out))
        p += 1


def search_refs(terms=SEARCH_TERMS, since: date | None = None) -> list[str]:
    refs = []
    for t in terms:
        params = {"queryTerm": t, "onlyUpdates": "false", "sortingProperty": "PUBLICATION_DATE", "direction": "DESC"}
        if since:
            params["fromDate"] = since.isoformat()
        txt = _get(f"{BASE}/export", params=params).content.decode("utf-8-sig")
        body = txt.split("\n", 1)[1] if txt.startswith("#") else txt
        refs += [r["swissmedicRef"] for r in csv.DictReader(io.StringIO(body)) if r.get("publicationDate")]
    return list(dict.fromkeys(refs))


def publication(ref: str) -> dict:
    return _get(f"{BASE}/{ref}").json()


def letter(pub: dict) -> tuple[str, str, str]:
    """(text, language, link) of the best letter: English if present, else DE/FR/IT."""
    docs = list(enumerate(pub.get("documents") or []))
    docs.sort(key=lambda d: LANG_ORDER.index(d[1].get("language")) if d[1].get("language") in LANG_ORDER else 9)
    for n, d in docs:
        url = f"{BASE}/{pub['swissmedicRef']}/documents/{n}"
        r = _get(url)
        if r.status_code == 200 and r.content[:4] == b"%PDF":
            return pdf_text(r.content), d.get("language") or "", url
    return "", "", ""


# ---------------------------------------------------------------- MRI filter
_I = re.IGNORECASE
MRI_LOCAL = re.compile(r"\b(?:MRT|Magnetresonanz\w*|Kernspin\w*|IRM|r[ée]sonance magn[ée]tique|"
                       r"risonanza magnetica|RM[- ]?(?:conditional|compatibil\w+))\b", _I)
MRI_WORD = re.compile(r"\b(?:MRI|MR|NMR|MRT|IRM)\b|magnetic resonance|Magnetresonanz|r[ée]sonance magn[ée]tique|"
                      r"risonanza magnetica", _I)


def head_text(pub: dict) -> str:
    devs = pub.get("devices") or []
    return " ".join([pub.get("hersteller") or "", pub.get("begruendung") or ""] +
                    [f"{d.get('handelsname') or ''} {d.get('beschreibungKlasse') or ''} {d.get('model') or ''}"
                     for d in devs])


def mri_relevant(pub: dict, text: str) -> tuple[bool, str]:
    head = head_text(pub)
    if MRI_DEVICE.search(head) or MRI_LOCAL.search(head):
        return True, "device/description"
    hits = sum(1 for rx in MRI_TEXT if rx.search(text)) + bool(MRI_LOCAL.search(text))
    words = len(MRI_WORD.findall(text))
    if hits >= 2 or (hits >= 1 and words >= 3):
        return True, f"letter text ({hits} patterns, {words} mentions)"
    return False, ""


def is_ivd(pub: dict) -> bool:
    devs = pub.get("devices") or []
    return bool(devs) and all(str(d.get("beschreibungKlasse") or "").startswith("IVD") or
                              IVD.search(str(d.get("beschreibungKlasse") or "")) for d in devs)


# ---------------------------------------------------------------- rows
def _join(vals, limit=500):
    s = "; ".join(dict.fromkeys(v.strip() for v in vals if v and v.strip()))
    return (s[:limit] + " ...") if len(s) > limit else s


def to_row(pub: dict, text: str, lang: str, link: str) -> dict:
    A, NS = db.AWAITING, db.NOT_STATED
    ref = pub["swissmedicRef"]
    devs = pub.get("devices") or []
    header = "\n".join([
        f"Swissmedic reference: {ref}",
        f"Manufacturer: {pub.get('hersteller') or ''}",
        f"Published: {pub.get('publikationsDatum')}  Status: {pub.get('status')} ({pub.get('statusDatum')})",
        *([f"Reason for update: {pub['begruendung']}"] if pub.get("begruendung") else []),
        *(f"Device: {d.get('handelsname')} | type: {d.get('beschreibungKlasse')} | model: {d.get('model')} | "
          f"lot: {d.get('lot')} | SN: {d.get('sn')} | software: {d.get('swVersion')}" for d in devs),
        f"Letter language used: {lang or 'none'}",
    ])
    row = {
        "incident_id": f"SWISSMEDIC-{ref}",
        "database_name": DATABASE_NAME,
        "database_identifier": ref,
        "record_type": "Recall / FSN",  # Thomas 2026-12-10: one category for recalls and field safety notices
        "report_link": f"https://fsca.swissmedic.ch/mep/#?q={ref}",
        # Swissmedic does not state the FSN letter date in its data: the publication date is used
        "incident_date": pub.get("publikationsDatum") or NS,
        "incident_date_source": "Original" if pub.get("publikationsDatum") else "n/a",
        "date_reported": pub.get("publikationsDatum") or NS,
        "country": "CH", "country_source": "Original",
        "reported_event_type": "Field Safety Corrective Action" + (" (update)" if pub.get("status") not in (None, "FIRST") else ""),
        "reported_device": _join(d.get("handelsname") for d in devs) or NS,
        "reported_manufacturer": (pub.get("hersteller") or "").strip() or NS,
        "device_code": _join([d.get("beschreibungKlasse") for d in devs], 300) or NS,
        "mri_incident": A,
        "involved_device": A, "involved_device_source": "Awaiting LLM",
        "involved_manufacturer": A, "involved_manufacturer_source": "Awaiting LLM",
        "patient_outcome": A, "patient_outcome_source": "Awaiting LLM",
        "original_text": header + "\n\n--- Field Safety Notice letter ---\n" + (text or "[PDF not available]"),
    }
    for c in db.LLM_ONLY:
        row[c] = A
    return row


# ---------------------------------------------------------------- job
def run(refs: list[str], store=None, dry_run=False, log=print) -> dict:
    stats, kept, written = {"fscas": len(refs), "ivd_skipped": 0, "with_text": 0, "kept": 0}, [], 0
    existing = set()
    if store:
        existing = {r["incident_id"] for r in store.query(
            "SELECT incident_id FROM incidents WHERE database_name=?", (DATABASE_NAME,))}
    for i, ref in enumerate(refs, 1):
        try:
            pub = publication(ref)
            if is_ivd(pub) and not MRI_WORD.search(head_text(pub)):
                stats["ivd_skipped"] += 1
                continue
            text, lang, link = letter(pub)
        except Exception as ex:  # one bad record must not stop the run
            log(f"  ! {ref}: {ex}", flush=True)
            continue
        stats["with_text"] += bool(text)
        ok, why = mri_relevant(pub, text)
        if not ok:
            continue
        row = to_row(pub, text, lang, link)
        if row["incident_id"] in existing:
            row = db.strip_llm_owned(row)
        kept.append(row)
        stats["kept"] += 1
        log(f"  MRI: {pub.get('publikationsDatum')} {ref} {row['reported_manufacturer'][:30]} | "
            f"{row['reported_device'][:60]} ({why})", flush=True)
        if store and not dry_run and len(kept) - written >= 25:
            store.execute_many([db.upsert_sql(r) for r in kept[written:]])
            written = len(kept)
        if i % 50 == 0:
            log(f"  ... {i}/{len(refs)} checked, {stats['kept']} kept", flush=True)
    if store and not dry_run and len(kept) > written:
        store.execute_many([db.upsert_sql(r) for r in kept[written:]])
    stats["rows"] = kept
    return stats


def main(argv=None):
    ap = argparse.ArgumentParser()
    ap.add_argument("--since", help="ISO date; default 45 days back (monthly run)")
    ap.add_argument("--backfill", action="store_true", help="whole history via keyword search")
    ap.add_argument("--local", help="SQLite file instead of Turso")
    ap.add_argument("--dry-run", action="store_true")
    ap.add_argument("--limit", type=int)
    ap.add_argument("--dump", help="write kept rows as JSON here")
    a = ap.parse_args(argv)
    if a.backfill:
        refs = search_refs()
    else:
        since = date.fromisoformat(a.since) if a.since else date.today() - timedelta(days=45)
        refs = recent_refs(since)
    if a.limit:
        refs = refs[:a.limit]
    print(f"{len(refs)} FSCAs to check")
    store = None
    if not a.dry_run or a.local:
        from .store import connect
        store = connect(a.local)
        if a.local:
            store.query(db.SCHEMA.split(";")[0])
    st = run(refs, store, a.dry_run)
    if a.dump:
        json.dump(st["rows"], open(a.dump, "w"), indent=1, ensure_ascii=False)
    print(json.dumps({k: v for k, v in st.items() if k != "rows"}))


if __name__ == "__main__":
    main()
