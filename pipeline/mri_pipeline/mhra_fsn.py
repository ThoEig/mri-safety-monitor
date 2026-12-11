"""UK MHRA Field Safety Notices -> shared `incidents` table (record_type 'Field Safety Notice').

Sources (all public, Open Government Licence v3):
  * GOV.UK Search + Content API: one weekly "Field Safety Notices: <week>" page since 2015,
    each listing manufacturer, device, FSN date, description, MHRA reference and a link to the PDF.
  * MHRA's Filecamp share (mhra-gov.filecamp.com): the manufacturer letters (PDF).
    Links since ~2019 are per-file shares (/s/<token>/d). Older pages link to a retired
    domain, so those PDFs are found in the archive folder tree by manufacturer + year.

Only notices that pass the MRI keyword filter are stored (Thomas's decision); the daily LLM run
then decides mri_incident Yes/No and fills the analysis fields.

Usage:
  python -m mri_pipeline.mhra_fsn --since 2026-10-01            # monthly run (Turso via env vars)
  python -m mri_pipeline.mhra_fsn --since 2014-01-01 --local x.sqlite --dry-run
"""
from __future__ import annotations

import argparse
import html
import io
import json
import re
import sys
import time
from datetime import date, datetime, timedelta

import logging

import requests

logging.getLogger("pypdf").setLevel(logging.ERROR)

from . import db

DATABASE_NAME = "UK MHRA Field Safety Notices"
GOVUK = "https://www.gov.uk"
FILECAMP = "https://mhra-gov.filecamp.com"
ARCHIVE_SHARE, ARCHIVE_ROOT = "ZOxdOzRzP22RziUW", "SJIDqLQCNrHJocBg"
PAUSE = 0.5  # seconds between requests to either host

S = requests.Session()  # note: Filecamp answers 403 to some custom User-Agents, keep the default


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


# ---------------------------------------------------------------- GOV.UK index
def weekly_pages(since: date) -> list[dict]:
    out, start = [], 0
    while True:
        r = _get(f"{GOVUK}/api/search.json", params={
            "filter_format": "medical_safety_alert", "filter_alert_type": "field-safety-notices",
            "fields": "title,link,public_timestamp", "order": "-public_timestamp",
            "count": 200, "start": start}).json()
        res = r["results"]
        out += [p for p in res if p["public_timestamp"][:10] >= since.isoformat()]
        if not res or res[-1]["public_timestamp"][:10] < since.isoformat() or start + 200 >= r["total"]:
            return out
        start += 200


_HEAD = re.compile(r'<h([23])[^>]*>(.*?)</h\1>', re.S)
_P = re.compile(r'<p>(.*?)</p>', re.S)
_A = re.compile(r'<a[^>]*href="([^"]+)"[^>]*>(.*?)</a>', re.S)
_TAG = re.compile(r'<[^>]+>')
_REF = re.compile(r'\b(\d{4}/\d{3}/\d{3}/\d{3}/\d{3})\b')


def _text(s: str) -> str:
    return re.sub(r'\s+', ' ', html.unescape(_TAG.sub(' ', s))).strip()


def parse_week(page: dict) -> list[dict]:
    """Split a weekly page into one entry per notice."""
    body = _get(f"{GOVUK}/api/content{page['link']}").json()["details"]["body"]
    heads = list(_HEAD.finditer(body))
    entries = []
    for i, h in enumerate(heads):
        chunk = body[h.end(): heads[i + 1].start() if i + 1 < len(heads) else len(body)]
        if "MHRA reference" not in chunk:
            continue
        title = _text(h.group(2))
        manu, _, device = title.partition(":")
        paras = [p for p in _P.findall(chunk)]
        ref_para = next(p for p in paras if "MHRA reference" in p)
        a = _A.search(ref_para)
        refs = _REF.findall(_text(ref_para))
        other = [_text(p) for p in paras if p is not ref_para]
        entries.append({
            "title": title,
            "manufacturer": manu.strip(),
            "device": (device or manu).strip(),
            "fsn_date": other[0] if other else "",
            "details": other[1:],
            "mhra_ref": refs[-1] if refs else (_text(a.group(2)) if a else ""),
            "pdf_link": html.unescape(a.group(1)) if a else "",
            "week_page": GOVUK + page["link"],
            "published": page["public_timestamp"][:10],
        })
    return entries


# ---------------------------------------------------------------- PDFs
def _share_file(token: str) -> tuple[str, str] | None:
    r = _get(f"{FILECAMP}/api/shares/{token}", headers={"FC-Share": token})
    if r.status_code != 200:
        return None
    sh = r.json().get("Share") or {}
    if sh.get("Type") == 1:  # a folder share: take the first PDF in it
        f = _get(f"{FILECAMP}/api/content/folder/{sh.get('Refuniq')}?type=2", headers={"FC-Share": token})
        pdfs = [x for x in (f.json().get("Content") or []) if str(x.get("Name", "")).lower().endswith(".pdf")] \
            if f.status_code == 200 else []
        return (pdfs[0]["Uniq"], pdfs[0]["Name"]) if pdfs else None
    return (sh["Refuniq"], sh.get("Refname", "")) if sh.get("Refuniq") else None


def _download(uniq: str, token: str) -> bytes | None:
    r = _get(f"{FILECAMP}/api/serve/{uniq}", headers={"FC-Share": token})
    return r.content if r.status_code == 200 else None


def pdf_text(data: bytes) -> str:
    from pypdf import PdfReader
    try:
        rd = PdfReader(io.BytesIO(data))
        return "\n".join((p.extract_text() or "") for p in rd.pages).strip()
    except Exception as e:  # damaged or encrypted PDF
        return f"[PDF text extraction failed: {e}]"


class Archive:
    """Folder tree of all FSN PDFs since 2014, for notices whose GOV.UK link is dead."""

    def __init__(self):
        self.files: list[dict] = []
        self.years: set[str] = set()

    def _list(self, uniq, ty):
        r = _get(f"{FILECAMP}/api/content/folder/{uniq}?type={ty}", headers={"FC-Share": ARCHIVE_SHARE})
        return (r.json().get("Content") or []) if r.status_code == 200 else []

    def load(self, years: set[str]):
        self.years |= years
        seen = {f["Uniq"] for f in self.files}
        tops = [f for f in self._list(ARCHIVE_ROOT, 0) if "Type" not in f]
        stack = [f["Uniq"] for f in tops if f["Name"].lstrip("#_") in years]
        while stack:
            u = stack.pop()
            for x in self._list(u, 0) + self._list(u, 2):
                if x["Uniq"] in seen:
                    continue
                seen.add(x["Uniq"])
                (stack.append(x["Uniq"]) if "Type" not in x else self.files.append(x))

    def find(self, e: dict) -> dict | None:
        """Match a notice to an archive PDF: manufacturer name in the file name, and the weekly
        folder closest to the GOV.UK publication date (folders are named e.g. 'January 18 to 22 2016')."""
        pub = date.fromisoformat(e["published"])
        years = {str(pub.year), str(pub.year - 1)} if pub.month == 1 else {str(pub.year)}
        missing = years - self.years
        if missing:
            self.load(missing)
        norm = lambda t: re.sub(r'[^a-z0-9]', '', t.lower())
        words = [w for w in re.findall(r'[a-z0-9]+', e["manufacturer"].lower()) if len(w) >= 3]
        keys = [k for k in {norm(e["manufacturer"])[:10], words[0] if words else ""} if len(k) >= 3]
        fsn_day = norm(e["fsn_date"])
        best, best_score = [], None
        for f in self.files:
            name = norm(f["Name"])
            if not any(k in name for k in keys):
                continue
            wk = _folder_date(f["Path"])
            if not wk:
                continue
            dist = abs((pub - wk).days)
            if dist > 21:
                continue
            score = (dist - (5 if fsn_day and fsn_day in name else 0))
            if best_score is None or score < best_score:
                best, best_score = [f], score
            elif score == best_score:
                best.append(f)
        return best[0] if len(best) == 1 else None


def _folder_date(path: str) -> date | None:
    parts = path.split("/")
    if len(parts) < 3:
        return None
    m = re.match(r'(?:\d+_)?([A-Za-z]+)\s+(\d{1,2})\b.*?(\d{4})?$', parts[-2].strip())
    year = re.search(r'(\d{4})', parts[-2]) or re.search(r'(\d{4})', parts[-3])
    if not m or m.group(1).lower() not in _MONTHS or not year:
        return None
    try:
        return date(int(year.group(1)), _MONTHS[m.group(1).lower()], int(m.group(2)))
    except ValueError:
        return None


def fetch_letter(e: dict, archive: Archive) -> tuple[str, str]:
    """Return (text, public link)."""
    m = re.search(r'mhra-gov\.filecamp\.com/s/(?:d/)?([A-Za-z0-9]{8,})', e["pdf_link"])
    if m:
        token = m.group(1)
        f = _share_file(token)
        if f:
            data = _download(f[0], token)
            if data:
                return pdf_text(data), e["pdf_link"]
    hit = archive.find(e)
    if hit:
        data = _download(hit["Uniq"], ARCHIVE_SHARE)
        if data:
            return pdf_text(data), f"{FILECAMP}/s/{ARCHIVE_SHARE}/fo  ({hit['Path']})"
    return "", e["pdf_link"] or e["week_page"]


# ---------------------------------------------------------------- MRI filter
_I = re.IGNORECASE
MR = r"(?:MRI|MR|NMR|magnetic resonance)"
# device itself is MRI equipment or an MRI accessory
MRI_DEVICE = re.compile(rf"\b(?:{MR}\b|magnetom|ingenia|achieva|signa|"
                        r"\bMR[- ]?(?:conditional|safe|scanner|system|coil|compatible)\b)", _I)
# MRI safety content in the letter (labelling change, heating, MR conditions, projectile, scanner faults)
MRI_TEXT = [
    re.compile(rf"\b{MR}[- ]?(?:conditional|unsafe|safety|safe|compatib\w+|environment|scan\w*|exam\w*|labell?ing|suite|room|zone|system|coil)\b", _I),
    re.compile(r"\bmagnetic resonance\b", _I),
    re.compile(r"\b(?:1\.5|3(?:\.0)?|7)\s?-?\s?(?:T|tesla)\b(?![a-z])", _I),
    re.compile(r"\b(?:specific absorption rate|RF[- ]induced heating|gradient (?:field|coil)|static magnetic field|spatial (?:field )?gradient|quench|helium|cryogen)\b", _I),
]
IVD = re.compile(r"\bIVDs?\b|in[- ]vitro diagnostic", _I)
MRI_WORD = re.compile(rf"\b{MR}\b|magnetic resonance", _I)


def mri_relevant(e: dict, text: str) -> tuple[bool, str]:
    head = " ".join([e["title"], *e["details"]])
    if MRI_DEVICE.search(head):
        return True, "device/description"
    hits = sum(1 for rx in MRI_TEXT if rx.search(text))
    words = len(MRI_WORD.findall(text))
    if hits >= 2 or (hits >= 1 and words >= 3):
        return True, f"letter text ({hits} patterns, {words} mentions)"
    return False, ""


# ---------------------------------------------------------------- rows
_MONTHS = {m: i for i, m in enumerate(["january", "february", "march", "april", "may", "june", "july", "august",
                                        "september", "october", "november", "december"], 1)}


def iso_date(s: str) -> str | None:
    m = re.search(r'(\d{1,2})?\s*([A-Za-z]+)\s+(\d{4})', s or "")
    if not m or m.group(2).lower() not in _MONTHS:
        return None
    d = f"{m.group(3)}-{_MONTHS[m.group(2).lower()]:02d}"
    return f"{d}-{int(m.group(1)):02d}" if m.group(1) else d


def to_row(e: dict, text: str, link: str) -> dict:
    A, NS = db.AWAITING, db.NOT_STATED
    ident = e["mhra_ref"] or f"{e['published']}-{re.sub(r'[^A-Za-z0-9]+', '-', e['title'])[:60]}"
    inc = iso_date(e["fsn_date"])
    header = "\n".join([f"Title: {e['title']}", f"FSN date: {e['fsn_date']}", *e["details"],
                        f"MHRA reference: {e['mhra_ref']}", f"Listed on: {e['week_page']}"])
    row = {
        "incident_id": f"MHRA-{ident}",
        "database_name": DATABASE_NAME,
        "database_identifier": ident,
        "record_type": "Recall / FSN",  # Thomas 2026-12-10: one category for recalls and field safety notices
        "report_link": link,
        "incident_date": inc or NS, "incident_date_source": "Original" if inc else "n/a",
        "date_reported": e["published"],
        "country": "GB", "country_source": "Original",
        "reported_event_type": "Field Safety Notice",
        "reported_device": e["device"] or NS,
        "reported_manufacturer": e["manufacturer"] or NS,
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


# ---------------------------------------------------------------- job
def _log(*a, **k):
    print(*a, **k)


def process_notice(e: dict, archive: "Archive", existing: set | None = None, log=print) -> tuple[str, dict | None, str]:
    """Extraction steps for ONE notice (used by run() and by health.check_mhra).
    Returns (verdict, row or None, reason). Verdicts: stored | not_mri | ivd_skipped | letter_failed."""
    if IVD.search(" ".join([e["title"], *e["details"]])) and not MRI_WORD.search(e["title"]):
        return "ivd_skipped", None, "IVD"  # in-vitro diagnostics never concern MRI safety: no PDF download
    try:
        text, link = fetch_letter(e, archive)
    except Exception as ex:  # one bad link must not stop the run
        log(f"  ! letter failed for {e['title'][:60]}: {ex}", flush=True)
        text, link = "", e["pdf_link"] or e["week_page"]
    ok, why = mri_relevant(e, text)
    if not ok:
        return ("not_mri" if text else "letter_failed"), None, "" if text else "no letter"
    row = to_row(e, text, link)
    if existing and row["incident_id"] in existing:
        row = db.strip_llm_owned(row)
    return "stored", row, why if text else f"{why}, no letter"


def _record_seen(store, items: list[tuple[str, str, str]]) -> None:
    """Write verdicts to the health check ledger (table created by health.ensure_schema)."""
    store.query("CREATE TABLE IF NOT EXISTS health_seen (source TEXT, record_key TEXT, period TEXT, verdict TEXT,"
                " checked_at TEXT, PRIMARY KEY (source, record_key))")
    store.execute_many([("INSERT OR REPLACE INTO health_seen VALUES (?,?,?,?,?)",
                         ("UK MHRA FSN", k, period, v, db.now())) for k, period, v in items])


def run(since: date, store=None, dry_run=False, limit=None, log=print, until: date | None = None) -> dict:
    pages = [p for p in weekly_pages(since) if not until or p["public_timestamp"][:10] < until.isoformat()]
    log(f"{len(pages)} weekly FSN pages since {since}")
    archive, stats, kept = Archive(), {"notices": 0, "with_text": 0, "kept": 0}, []
    existing, written = set(), 0
    if store:
        existing = {r["incident_id"] for r in store.query(
            "SELECT incident_id FROM incidents WHERE database_name=?", (DATABASE_NAME,))}
    seen_rows = []  # verdicts for the health check ledger (health_seen)
    for p in pages:
        for e in parse_week(p):
            stats["notices"] += 1
            verdict, row, why = process_notice(e, archive, existing, log)
            seen_rows.append((row["incident_id"] if row else to_row(e, "", "")["incident_id"],
                              GOVUK + p["link"], verdict))
            if verdict == "ivd_skipped":
                stats["skipped_ivd"] = stats.get("skipped_ivd", 0) + 1
                continue
            stats["with_text"] += verdict in ("stored", "not_mri") and not why.endswith("no letter")
            if verdict != "stored":
                continue
            kept.append(row)
            stats["kept"] += 1
            log(f"  MRI: {e['published']} {e['title'][:80]} ({why})", flush=True)
            if limit and stats["notices"] >= limit:
                break
        if store and not dry_run and len(kept) > written:
            store.execute_many([db.upsert_sql(r) for r in kept[written:]])
            written = len(kept)
        if store and not dry_run and seen_rows:
            _record_seen(store, seen_rows)  # after the rows, so "stored" is never recorded for an unsaved row
            seen_rows = []
        if limit and stats["notices"] >= limit:
            break
    stats["rows"] = kept
    return stats


def main(argv=None):
    ap = argparse.ArgumentParser()
    ap.add_argument("--since", help="ISO date; default 90 days back")
    ap.add_argument("--until", help="ISO date, exclusive (for backfill chunks)")
    ap.add_argument("--local", help="SQLite file instead of Turso")
    ap.add_argument("--dry-run", action="store_true")
    ap.add_argument("--limit", type=int)
    ap.add_argument("--dump", help="write kept rows as JSON here")
    a = ap.parse_args(argv)
    since = date.fromisoformat(a.since) if a.since else date.today() - timedelta(days=90)
    store = None
    if not a.dry_run or a.local:
        from .store import connect
        store = connect(a.local)
    st = run(since, store, a.dry_run, a.limit, until=date.fromisoformat(a.until) if a.until else None)
    if a.dump:
        json.dump(st["rows"], open(a.dump, "w"), indent=1)
    print(json.dumps({k: v for k, v in st.items() if k != "rows"}))


if __name__ == "__main__":
    main()
