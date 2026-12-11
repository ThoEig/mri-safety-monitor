"""Scientific publications (PubMed) -> shared `incidents` table (added 2026-12-10).

Thomas (2026-12-10): papers go into the same table as the regulator records, as
record_type "Scientific Publication", so the dashboard can show them as a selectable record type that is
kept out of the incident counts. Only MRI-safety-relevant papers are loaded (search below), because LLM
capacity is scarce.

Storage rule (Thomas 2026-12-10): store only the link, the bibliographic data and the ABSTRACT (plus LLM
results). The LLM reads the full paper where it is freely available (PMC open-access full text, fetched on the fly by llm.report_block via full_text()), but the full text is never stored.

Sources:
  PubMed E-utilities (eutils.ncbi.nlm.nih.gov): esearch + efetch XML. No key: max 3 requests/s (we use ~2/s).
  PMC (same host): open-access flag at import ("open access"[filter]); full text XML (efetch db=pmc) at
  analysis time. Europe PMC (www.ebi.ac.uk, allowed too) was too slow (15-40 s per call on 2026-12-10).

Row layout: incident_id PUBMED-<PMID>, database_name "PubMed", database_identifier PMID,
report_link pubmed.ncbi.nlm.nih.gov/<PMID>/, date_reported = publication date, reported_event_type =
PubMed publication types, extra columns study_type (LLM), doi, authors, journal, text_basis
("Full text (PMC open access)" / "Abstract only"). LLM fields "Awaiting LLM Analysis".

Double counting: a case report can describe an event that is also in MAUDE. Publications are a separate
record type and are never added to incident totals; they are not merged with regulator records.

Usage:
  python -m mri_pipeline.literature --backfill            # full history (~9,300 papers, ~150 requests)
  python -m mri_pipeline.literature                       # monthly: papers added to PubMed in the last 45 days
  python -m mri_pipeline.literature --since 2026-01-01 --dry-run --dump rows.json
"""
from __future__ import annotations

import argparse
import html
import json
import re
import time
import xml.etree.ElementTree as ET
from datetime import date, timedelta

import requests

from . import db

DATABASE_NAME = "PubMed"
RECORD_TYPE = "Scientific Publication"
EUTILS = "https://eutils.ncbi.nlm.nih.gov/entrez/eutils"
EPMC = "https://www.ebi.ac.uk/europepmc/webservices/rest"
PAUSE = 0.5
TEXT_FULL = "Full text (PMC open access)"
TEXT_ABSTRACT = "Abstract only"
MAX_FULLTEXT_CHARS = 15000  # what the LLM gets of the body (after the abstract); never stored

# MRI safety papers: MeSH "MRI/adverse effects", MR safety/conditional wording, MRI-titled papers on
# implants/devices AND a hazard word, or MRI + burn/projectile wording. Contrast agent papers are left out.
QUERY = (
    '(("Magnetic Resonance Imaging/adverse effects"[Mesh])'
    ' OR ("MR conditional"[tiab] OR "MRI conditional"[tiab] OR "MR safety"[tiab] OR "MRI safety"[tiab]'
    ' OR "MR safe"[tiab] OR "MR unsafe"[tiab] OR "MRI-related"[ti] OR "MRI-induced"[ti])'
    ' OR ((MRI[ti] OR "magnetic resonance"[ti] OR "MR imaging"[ti] OR "MR scan"[ti] OR "MR environment"[ti]'
    ' OR "MR scanner"[ti] OR "MR"[ti] OR "1.5 T"[ti] OR "3 T"[ti] OR "7 T"[ti] OR "3T"[ti] OR "7T"[ti])'
    ' AND (implant*[ti] OR pacemaker*[ti] OR defibrillator*[ti] OR neurostimulat*[ti] OR stimulator*[ti]'
    ' OR "deep brain stimulation"[ti] OR cochlear[ti] OR device*[ti] OR lead[ti] OR leads[ti] OR stent*[ti]'
    ' OR clip*[ti] OR tattoo*[ti] OR "foreign body"[ti] OR "foreign bodies"[ti] OR prosthes*[ti]'
    ' OR electrode*[ti] OR pump*[ti] OR shunt*[ti] OR "CIED"[ti] OR "ICD"[ti] OR metal*[ti])'
    ' AND (safety[tiab] OR safe[tiab] OR heating[tiab] OR burn*[tiab] OR adverse[tiab] OR torque[tiab]'
    ' OR displacement[tiab] OR malfunction*[tiab] OR "specific absorption rate"[tiab] OR injur*[tiab]'
    ' OR hazard*[tiab] OR complication*[tiab] OR "magnetically induced"[tiab] OR "RF-induced"[tiab]))'
    ' OR ((MRI[tiab] OR "magnetic resonance"[tiab]) AND (projectile*[tiab] OR "missile effect"[tiab]'
    ' OR "RF burn*"[tiab] OR "radiofrequency burn*"[tiab] OR "MRI burn*"[tiab] OR "MR burn*"[tiab]'
    ' OR (quench[tiab] AND (helium[tiab] OR magnet[tiab])))))'
    ' NOT (gadolinium[ti] OR "contrast agent*"[ti] OR "contrast media"[ti] OR nephrogenic[ti])'
)
MONTHS = {m: i for i, m in enumerate(
    ["jan", "feb", "mar", "apr", "may", "jun", "jul", "aug", "sep", "oct", "nov", "dec"], 1)}

_s = requests.Session()
_s.headers["User-Agent"] = "mri-safety-monitor/1.0 (hobby research database)"


def _get(url, params=None, data=None, timeout=120):
    for attempt in range(5):
        try:
            r = (_s.post(url, data=data, timeout=timeout) if data is not None
                 else _s.get(url, params=params, timeout=timeout))
            time.sleep(PAUSE)
            if r.status_code == 429 or r.status_code >= 500:
                raise IOError(f"HTTP {r.status_code}")
            return r
        except (IOError, requests.RequestException):
            if attempt == 4:
                raise
            time.sleep(5 * (attempt + 1))


# ---------- PubMed ----------
def search(since: str | None = None, until: str | None = None) -> list[str]:
    """PMIDs matching QUERY; since/until filter on the PubMed entry date (EDAT), YYYY-MM-DD."""
    p = {"db": "pubmed", "term": QUERY, "retmode": "json", "retmax": 10000}
    if since:
        p.update(datetype="edat", mindate=since.replace("-", "/"),
                 maxdate=(until or date.today().isoformat()).replace("-", "/"))
    r = _get(EUTILS + "/esearch.fcgi", data=p).json()["esearchresult"]
    ids = r["idlist"]
    if int(r["count"]) > len(ids):  # PubMed returns at most 10,000 per query: split by year
        ids = []
        for y in range(1975, date.today().year + 1):
            q = dict(p, datetype="pdat", mindate=f"{y}/01/01", maxdate=f"{y}/12/31")
            ids += _get(EUTILS + "/esearch.fcgi", data=q).json()["esearchresult"]["idlist"]
        ids = list(dict.fromkeys(ids))
    return ids


def _txt(el) -> str:
    return re.sub(r"\s+", " ", "".join(el.itertext())).strip() if el is not None else ""


def _date(y, m, d) -> str:
    if not y:
        return ""
    m = (m or "").strip()
    mm = int(m) if m.isdigit() else MONTHS.get(m[:3].lower())
    if not mm:
        return y
    return f"{y}-{mm:02d}" + (f"-{int(d):02d}" if d and d.isdigit() else "")


def parse(xml: str) -> list[dict]:
    out = []
    for a in ET.fromstring(xml).iter("PubmedArticle"):
        mc, art = a.find("MedlineCitation"), a.find("MedlineCitation/Article")
        pmid = mc.findtext("PMID")
        ids = {i.get("IdType"): (i.text or "").strip() for i in a.iterfind("PubmedData/ArticleIdList/ArticleId")}
        # publication date: electronic article date if given, else journal issue date
        ad, pd = art.find("ArticleDate"), art.find("Journal/JournalIssue/PubDate")
        pub = ""
        if ad is not None:
            pub = _date(ad.findtext("Year"), ad.findtext("Month"), ad.findtext("Day"))
        if not pub and pd is not None:
            pub = _date(pd.findtext("Year"), pd.findtext("Month"), pd.findtext("Day"))
            if not pub and pd.findtext("MedlineDate"):
                pub = (re.search(r"\d{4}", pd.findtext("MedlineDate")) or [""])[0]
        authors = []
        for au in art.iterfind("AuthorList/Author"):
            name = " ".join(x for x in (au.findtext("LastName"), au.findtext("Initials")) if x) or au.findtext("CollectiveName")
            if name:
                authors.append(name)
        affil = _txt(art.find("AuthorList/Author/AffiliationInfo/Affiliation"))
        abstract = []
        for t in art.iterfind("Abstract/AbstractText"):
            label = t.get("Label")
            abstract.append((f"{label}: " if label else "") + _txt(t))
        out.append({
            "pmid": pmid,
            "title": _txt(art.find("ArticleTitle")) or _txt(art.find("VernacularTitle")),
            "journal": _txt(art.find("Journal/Title")) or _txt(art.find("Journal/ISOAbbreviation")),
            "pub_date": pub,
            "authors": authors,
            "affiliation": affil,
            "abstract": "\n".join(abstract),
            "pub_types": [_txt(p) for p in art.iterfind("PublicationTypeList/PublicationType")],
            "mesh": [_txt(m.find("DescriptorName")) for m in mc.iterfind("MeshHeadingList/MeshHeading")],
            "keywords": [_txt(k) for k in mc.iterfind("KeywordList/Keyword")],
            "language": art.findtext("Language") or "",
            "doi": ids.get("doi", ""),
            "pmcid": ids.get("pmc", ""),
        })
    return out


def fetch(pmids: list[str], log=print) -> list[dict]:
    recs = []
    for i in range(0, len(pmids), 200):
        r = _get(EUTILS + "/efetch.fcgi", data={"db": "pubmed", "retmode": "xml", "id": ",".join(pmids[i:i + 200])})
        recs += parse(r.text)
        if i and i % 2000 == 0:
            log(f"  fetched {i}/{len(pmids)}")
    return recs


# ---------- PMC full text (NCBI) ----------
# Europe PMC was the first choice, but its REST API answered in 15-40 s per call (2026-12-10); NCBI PMC
# (same host as PubMed) answers in <1 s and serves the same open-access subset.
def open_access(pmcids: list[str]) -> set[str]:
    """The PMCIDs (e.g. "PMC123") that are in the PMC open-access subset (full text downloadable)."""
    nums = [p.removeprefix("PMC") for p in pmcids if p]
    oa = set()
    for i in range(0, len(nums), 200):
        term = "(" + " OR ".join(f"{n}[uid]" for n in nums[i:i + 200]) + ') AND "open access"[filter]'
        r = _get(EUTILS + "/esearch.fcgi", data={"db": "pmc", "term": term, "retmode": "json", "retmax": 500})
        oa |= {f"PMC{x}" for x in r.json()["esearchresult"]["idlist"]}
    return oa


_ft_cache: dict[str, str] = {}


def full_text(pmcid: str) -> str:
    """Body text of an open-access paper from PMC (references, tables and back matter dropped),
    capped at MAX_FULLTEXT_CHARS. Empty string if unavailable. Used only for the LLM, never stored."""
    if not pmcid:
        return ""
    if pmcid in _ft_cache:
        return _ft_cache[pmcid]
    txt = ""
    try:
        r = _get(EUTILS + "/efetch.fcgi", params={"db": "pmc", "id": pmcid.removeprefix("PMC")}, timeout=60)
        if r.status_code == 200 and "<body" in r.text:
            m = re.search(r"<body[\s>].*?</body>", r.text, flags=re.S)
            body = m.group(0) if m else ""
            body = re.sub(r"<(ref-list|table-wrap|table|fig|supplementary-material)[\s>].*?</\1>", " ", body, flags=re.S)
            body = re.sub(r"</(title|p|sec)>", "\n", body).replace("</label>", " ")
            body = html.unescape(re.sub(r"<[^>]+>", "", body))
            txt = re.sub(r"[ \t]+", " ", re.sub(r"\n\s*\n+", "\n", body)).strip()
            if len(txt) > MAX_FULLTEXT_CHARS:
                txt = txt[:MAX_FULLTEXT_CHARS] + " [... full text cut]"
    except Exception:
        txt = ""
    _ft_cache[pmcid] = txt
    return txt


def pmcid_of(row: dict) -> str:
    """PMCID from a stored publication row (header line of original_text), only if full text is available."""
    if row.get("text_basis") != TEXT_FULL:
        return ""
    m = re.search(r"^PMCID: (PMC\d+)", row.get("original_text") or "", flags=re.M)
    return m.group(1) if m else ""


# ---------- rows ----------
def to_row(rec: dict, oa: set) -> dict:
    A, NS = db.AWAITING, db.NOT_STATED
    pmcid = rec["pmcid"]
    has_ft = bool(pmcid and pmcid in oa)
    authors = rec["authors"]
    auth = ", ".join(authors[:6]) + (", et al." if len(authors) > 6 else "")
    lines = [
        f"Title: {rec['title']}",
        f"Journal: {rec['journal']}",
        f"Published: {rec['pub_date'] or NS}",
        f"Authors: {auth or NS}",
        f"First author affiliation: {rec['affiliation'] or NS}",
        f"Publication type (PubMed): {'; '.join(rec['pub_types']) or NS}",
        f"PMID: {rec['pmid']}",
    ]
    if rec["doi"]:
        lines.append(f"DOI: {rec['doi']}")
    if pmcid:
        lines.append(f"PMCID: {pmcid}")
    if rec["mesh"]:
        lines.append(f"MeSH terms: {'; '.join(rec['mesh'])}")
    if rec["keywords"]:
        lines.append(f"Keywords: {'; '.join(rec['keywords'])}")
    if rec["language"] and rec["language"] != "eng":
        lines.append(f"Language: {rec['language']}")
    lines += ["", "Abstract:", rec["abstract"] or "(no abstract in PubMed)"]
    row = {
        "incident_id": f"PUBMED-{rec['pmid']}",
        "database_name": DATABASE_NAME,
        "database_identifier": rec["pmid"],
        "record_type": RECORD_TYPE,
        "report_link": f"https://pubmed.ncbi.nlm.nih.gov/{rec['pmid']}/",
        "incident_date": A, "incident_date_source": "Awaiting LLM",
        "date_reported": rec["pub_date"] or NS,
        "country": A, "country_source": "Awaiting LLM",
        "reported_event_type": "; ".join(rec["pub_types"]) or NS,
        "reported_device": NS,
        "reported_manufacturer": NS,
        "device_code": NS,
        "mri_incident": A,
        "involved_device": A, "involved_device_source": "Awaiting LLM",
        "involved_manufacturer": A, "involved_manufacturer_source": "Awaiting LLM",
        "patient_outcome": A, "patient_outcome_source": "Awaiting LLM",
        "original_text": "\n".join(lines),
        "study_type": A,
        "doi": rec["doi"] or NS,
        "authors": auth or NS,
        "journal": rec["journal"] or NS,
        "text_basis": TEXT_FULL if has_ft else TEXT_ABSTRACT,
    }
    for c in db.LLM_ONLY:
        row[c] = A
    return row


def run(store=None, since=None, dry_run=False, log=print) -> dict:
    pmids = search(since)
    log(f"PubMed: {len(pmids)} MRI safety papers" + (f" added since {since}" if since else ""))
    existing = set()
    if store:
        existing = {r["database_identifier"] for r in store.query(
            "SELECT database_identifier FROM incidents WHERE database_name=?", (DATABASE_NAME,))}
    new_ids = [p for p in pmids if p not in existing]
    recs = fetch(new_ids, log)
    oa = open_access([r["pmcid"] for r in recs])
    rows = [to_row(r, oa) for r in recs if r["pmid"]]
    if store and not dry_run and rows:
        store.execute_many([db.insert_sql(r) for r in rows])
    n_ft = sum(r["text_basis"] == TEXT_FULL for r in rows)
    log(f"{DATABASE_NAME}: {len(rows)} new papers ({n_ft} with open-access full text)"
        + (" [dry run]" if dry_run else ""))
    return {"found": len(pmids), "new": len(rows), "full_text": n_ft, "rows": rows}


def main(argv=None):
    ap = argparse.ArgumentParser()
    ap.add_argument("--backfill", action="store_true", help="whole PubMed history")
    ap.add_argument("--since", help="PubMed entry date from (YYYY-MM-DD); default 45 days back")
    ap.add_argument("--local")
    ap.add_argument("--dry-run", action="store_true")
    ap.add_argument("--dump")
    a = ap.parse_args(argv)
    since = None if a.backfill else (a.since or (date.today() - timedelta(days=45)).isoformat())
    store = None
    if not a.dry_run or a.local:
        from .store import connect
        store = connect(a.local)
    st = run(store, since, a.dry_run)
    if a.dump:
        json.dump(st["rows"], open(a.dump, "w"), indent=1, ensure_ascii=False)
    print(json.dumps({k: v for k, v in st.items() if k != "rows"}))


if __name__ == "__main__":
    main()
