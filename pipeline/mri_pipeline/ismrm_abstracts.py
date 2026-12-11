"""ISMRM annual meeting abstracts on MRI safety -> shared `incidents` table (added 2026-12-10).

Thomas (2026-12-10): add ISMRM as another scientific source, same table, record_type
"Scientific Publication" (like PubMed), kept out of incident counts on the dashboard.

Where the data comes from (public pages, no login):
  www.ismrm.org/<yy>/<yy>program.htm    program at a glance -> session pages (pf/, program-files/, program_files/)
  session pages list each abstract: number, title (linked to cds.ismrm.org/.../abstracts/NNNN.html),
  authors, affiliations and the public synopsis (2019+: Keywords/Motivation/Goal/Approach/Results/Impact).
  archive.ismrm.org/<yyyy>/<nnnn>.html  abstract page; ISMRM opens the proceedings to the public two years
  after the meeting (newer ones need a login), so the link points there.
Stored: title, authors, session, the public synopsis and the link only (same storage rule as PubMed).

Kept (strict, LLM capacity is scarce): abstracts in a session whose title is about safety/implants/heating,
or whose title/keywords match MRI safety terms. Contrast-agent abstracts are left out.

IDs ISMRM-<yyyy>-<abstract number>; database_name "ISMRM Annual Meeting abstracts"; date_reported = session
date; study_type etc. by the LLM (prompt v10 rule 11 covers all scientific publications).

Usage:
  python -m mri_pipeline.ismrm_abstracts --backfill          # 2015 .. this year (~4,000 session pages, ~1 h)
  python -m mri_pipeline.ismrm_abstracts                     # monthly: this and last year, only if not loaded yet
  python -m mri_pipeline.ismrm_abstracts --years 2024 --dry-run --dump rows.json
"""
from __future__ import annotations

import argparse
import html
import json
import re
import time
from datetime import date, datetime

import requests

from . import db

DATABASE_NAME = "ISMRM Annual Meeting abstracts"
RECORD_TYPE = "Scientific Publication"
FIRST_YEAR = 2015
PAUSE = 1.0
ARCHIVE = "https://archive.ismrm.org/{y}/{n}.html"

SAFETY_SESSION = re.compile(r"safety|implant|heating|\bSAR\b|PNS|nerve stimulation|hazard", re.I)
SAFETY_TEXT = re.compile(
    r"\bsafety\b|\bsafe\b|heating|\bSAR\b|specific absorption|implant|pacemaker|defibrillator|\bICD\b|\bCIED\b|"
    r"deep brain stim|\bDBS\b|neurostimulat|cochlear|stent|aneurysm clip|\bleads?\b|electrode|"
    r"peripheral nerve stim|\bPNS\b|projectile|missile|burn|torque|displacement|acoustic noise|hearing|"
    r"tattoo|MR[- ]conditional|MR[- ]unsafe|foreign bod|quench|adverse|injur|hazard", re.I)
EXCLUDE = re.compile(r"gadolinium|contrast agent|contrast media|\bGBCA", re.I)
MONTHS = {m: i for i, m in enumerate(["january", "february", "march", "april", "may", "june", "july",
                                       "august", "september", "october", "november", "december"], 1)}

_s = requests.Session()
_s.headers["User-Agent"] = "mri-safety-pipeline/0.1 (hobby research database)"


def _get(url):
    for attempt in range(4):
        try:
            r = _s.get(url, timeout=60)
            time.sleep(PAUSE)
            if r.status_code == 404:
                return ""
            if r.status_code == 429 or r.status_code >= 500:
                raise IOError(f"HTTP {r.status_code}")
            r.encoding = r.encoding if r.encoding and r.encoding.lower() != "iso-8859-1" else "utf-8"
            return r.text
        except (IOError, requests.RequestException):
            if attempt == 3:
                return ""
            time.sleep(10 * (attempt + 1))


def _text(fragment: str) -> str:
    fragment = re.sub(r"<(script|style).*?</\1>", " ", fragment, flags=re.S | re.I)
    fragment = re.sub(r"<br\s*/?>|</(div|p|tr|td|span)>", "\n", fragment, flags=re.I)
    t = html.unescape(re.sub(r"<[^>]+>", " ", fragment))
    t = re.sub(r"[ \t\xa0]+", " ", t)
    return re.sub(r"\n\s*\n+", "\n", t).strip()


def session_urls(year: int) -> list[str]:
    yy = f"{year % 100:02d}"
    page = _get(f"https://www.ismrm.org/{yy}/{yy}program.htm")
    urls = []
    for u in re.findall(r"""(?:href=["']|["'])((?:https?:)?(?://www\.ismrm\.org/%s/)?(?:pf|program-files|program_files)/[A-Za-z0-9_&.-]+\.htm)""" % yy, page):
        if u.startswith("//"):
            u = "https:" + u
        elif not u.startswith("http"):
            u = f"https://www.ismrm.org/{yy}/{u}"
        urls.append(u)
    return list(dict.fromkeys(urls))


ECHO = "https://echo.ismrm.org"


def echo_session_urls(year: int) -> list[str]:
    """From 2026 the program lives on echo.ismrm.org (server-rendered, public)."""
    page = _get(f"{ECHO}/program/ISMRM{year}/at-a-glance")
    ids = re.findall(r'href="/program/ISMRM%d/at-a-glance/session/(\d+)"' % year, page or "")
    return [f"{ECHO}/program/ISMRM{year}/at-a-glance/session/{i}" for i in dict.fromkeys(ids)]


def parse_echo_session(page: str, year: int, url: str) -> list[dict]:
    title_m = re.search(r"<title>(.*?)</title>", page, flags=re.S | re.I)
    session = _text(title_m.group(1)).split(" - ", 1)[-1] if title_m else ""
    head = _text(page[:15000])
    day = re.search(r"(?:Mon|Tues|Wednes|Thurs|Fri|Satur|Sun)day,\s+(\d{1,2} \w+ \d{4})", head)
    sdate = session_date(day.group(1) if day else head, year)
    out = []
    for row in re.split(r"<tr[\s>]", page, flags=re.I)[1:]:
        if "pres-number" not in row:
            continue
        prog = re.search(r'class="pres-number">\s*([\d-]+)', row)
        t = re.search(r'class="pres-title"[^>]*>(.*?)</(?:a|span)>', row, re.S)
        if not prog or not t:
            continue
        link = re.search(r'href="(/abstracts/view/[0-9a-f-]+)"', row)
        absno = re.search(r"/ISMRM%d/0*(\d+)/preview" % year, row)
        auth = re.search(r'class="pres-(?:authors|speaker)">(.*?)</div>', row, re.S)
        imp = re.search(r'class="pres-impact">(.*?)</div>', row, re.S)
        authors_aff = re.sub(r"\s+", " ", _text(auth.group(1).replace("<br>", " | "))).strip() if auth else ""
        authors = authors_aff.split(" | ")[0].strip()
        synopsis = authors_aff + (("\nImpact: " + re.sub(r"\s+", " ", re.sub(r"^\s*Impact:\s*", "", _text(imp.group(1)))).strip()) if imp else "")
        out.append({"number": absno.group(1) if absno else prog.group(1), "program_number": prog.group(1),
                    "title": re.sub(r"\s+", " ", _text(t.group(1))).strip(), "link": ECHO + link.group(1) if link else url,
                    "year": year, "session": session, "session_url": url, "date": sdate,
                    "synopsis": synopsis, "authors": authors})
    return out


def session_date(text: str, year: int) -> str:
    m = re.search(r"(\d{1,2}) (January|February|March|April|May|June|July|August|September|October|November|December) (\d{4})", text)
    if m:
        return f"{m.group(3)}-{MONTHS[m.group(2).lower()]:02d}-{int(m.group(1)):02d}"
    m = re.search(r"(January|February|March|April|May|June|July|August|September|October|November|December) (\d{1,2}),? (\d{4})", text)
    if m:
        return f"{m.group(3)}-{MONTHS[m.group(1).lower()]:02d}-{int(m.group(2)):02d}"
    return str(year)


def parse_session(page: str, year: int, url: str) -> list[dict]:
    yy = f"{year % 100:02d}"
    title_m = re.search(r"<title>(.*?)</title>", page, flags=re.S | re.I)
    session = re.sub(r"^ISMRM\d+\s*-\s*", "", _text(title_m.group(1))) if title_m else ""
    head = _text(page[:6000])
    sdate = session_date(head, year)
    link = re.compile(r"""href=["']https?://cds\.ismrm\.org/protected/%sMPresentations/abstracts/(\d+)(?:_\w+)?\.(?:html?|pdf)["'][^>]*>(.*?)</a>""" % yy, re.S | re.I)
    rows = re.split(r"<tr[\s>]", page, flags=re.I)
    found: dict[str, dict] = {}
    for row in rows:
        hits = link.findall(row)
        if not hits:
            continue
        num = hits[0][0]
        title = next((_text(t) for n, t in hits if n == num and _text(t)), "")
        body = _text(row[row.find(">") + 1:] if not row.lstrip().startswith("<") else row)
        rec = found.setdefault(num, {"number": num, "title": "", "text": ""})
        rec["title"] = rec["title"] or re.sub(r"\s+", " ", title)
        rec["text"] += ("\n" if rec["text"] else "") + body
    out = []
    for rec in found.values():
        txt = re.sub(r"\s+", " ", rec["text"])
        txt = re.sub(r"View (Presentation )?Video|Permission Withheld|View Poster", "", txt)
        if rec["title"] and rec["title"] in txt:
            txt = txt.split(rec["title"], 1)[1]
        txt = re.sub(r"^\s*(\d{2}:\d{2}\s*)?(%s\.?\s*)?(\d{1,3}\s+)?" % rec["number"], "", txt).strip()
        txt = re.sub(r"\s*(Keywords|Synopsis|Motivation|Goal\(s\)|Approach|Results|Impact):", r"\n\1:", txt)
        if not rec["title"]:   # older pages: title not inside the link; split "Title Author 1 , ..."
            m = re.match(r"(.+?)\s+((?:[A-Z][\w'’.-]*\s){1,4}[A-Z][\w'’-]+\s+\d+(?:\s*,\s*\d+)*\s*,)", txt)
            if m and len(m.group(1)) < 300:
                rec["title"], txt = m.group(1).strip(), txt[len(m.group(1)):].strip()
            else:
                rec["title"] = txt[:200]
        authors = ""
        m = re.match(r"(.+?)\s+1\s+[A-Z]", txt.split("\n", 1)[0])
        first = txt.split("\n", 1)[0]
        if m and " and " in m.group(1):
            authors = m.group(1)
        elif len(first) < 400 and "," in first:
            authors = re.split(r"(?<=[a-z])\s+(?=[A-Z][a-z]+ [a-z])", first)[0]
        authors = re.sub(r"\s+\d+(\s*,\s*\d+)*\s*(?=,|$)", "", authors).replace(" ,", ",").strip(" ,")
        rec.update(year=year, session=session, session_url=url, date=sdate, synopsis=txt.strip(), authors=authors)
        out.append(rec)
    return out


def relevant(rec: dict) -> bool:
    blob = f"{rec['title']} {rec['synopsis'][:3000]}"
    if EXCLUDE.search(rec["title"]):
        return False
    kw = re.search(r"Keywords:([^\n]*)", rec["synopsis"])
    if kw and re.search(r"\bsafety\b", kw.group(1), re.I):
        return True
    if SAFETY_SESSION.search(rec["session"]) and not re.search(r"contrast", rec["session"], re.I):
        return bool(SAFETY_TEXT.search(blob))
    return bool(SAFETY_TEXT.search(rec["title"])) and bool(re.search(
        r"safety|heating|SAR|implant|PNS|nerve stim|projectile|burn|torque|displacement|acoustic|conditional|hazard|injur",
        rec["title"], re.I))


def to_row(rec: dict) -> dict:
    A, NS = db.AWAITING, db.NOT_STATED
    y, n = rec["year"], rec["number"]
    lines = [
        f"Title: {rec['title']}",
        f"Conference: ISMRM Annual Meeting {y}, abstract {n}" + (f" (program {rec['program_number']})" if rec.get("program_number") else ""),
        f"Session: {rec['session'] or NS}",
        f"Presented: {rec['date']}",
        "",
        "Authors, affiliations and public synopsis (from the ISMRM program):",
        rec["synopsis"][:6000],
    ]
    authors = (rec.get("authors") or "")[:300] or NS
    return {
        "incident_id": f"ISMRM-{y}-{n}",
        "database_name": DATABASE_NAME,
        "database_identifier": f"{y}-{n}",
        "record_type": RECORD_TYPE,
        "report_link": rec.get("link") or ARCHIVE.format(y=y, n=n),
        "incident_date": A, "incident_date_source": "Awaiting LLM",
        "date_reported": rec["date"],
        "country": A, "country_source": "Awaiting LLM",
        "reported_event_type": "Conference abstract",
        "reported_device": NS, "reported_manufacturer": NS, "device_code": NS,
        "mri_incident": A,
        "involved_device": A, "involved_device_source": "Awaiting LLM",
        "involved_manufacturer": A, "involved_manufacturer_source": "Awaiting LLM",
        "patient_outcome": A, "patient_outcome_source": "Awaiting LLM",
        "original_text": "\n".join(lines),
        "study_type": A, "doi": f"10.58530/{y}/{n}" if y >= 2022 and n.isdigit() else NS,
        "authors": authors or NS, "journal": f"Proc. ISMRM {y}", "text_basis": "Abstract only",
        **{c: A for c in db.LLM_ONLY},
    }


def collect(years: list[int], log=print) -> list[dict]:
    recs = []
    for y in years:
        urls = session_urls(y)
        parse = parse_session
        if not urls:   # 2026+: program on echo.ismrm.org
            urls, parse = echo_session_urls(y), parse_echo_session
        log(f"ISMRM {y}: {len(urls)} session pages")
        seen = set()
        for k, u in enumerate(urls):
            page = _get(u)
            for rec in parse(page, y, u) if page else []:
                if rec["number"] in seen or not relevant(rec):
                    continue
                seen.add(rec["number"])
                recs.append(rec)
            if k and k % 100 == 0:
                log(f"  {y}: {k}/{len(urls)} pages, {len(seen)} safety abstracts so far")
        log(f"ISMRM {y}: {len(seen)} MRI safety abstracts")
    return recs


def run(store=None, years=None, dry_run=False, monthly=False, log=print) -> dict:
    this = date.today().year
    years = years or [this - 1, this]
    if store and monthly:   # the program appears once a year: skip years already loaded
        done = {int(r["y"]) for r in store.query(
            "SELECT DISTINCT substr(database_identifier,1,4) y FROM incidents WHERE database_name=?", (DATABASE_NAME,))}
        years = [y for y in years if y not in done]
        if not years:
            log("ISMRM: nothing new (years already loaded)")
            return {"years": [], "found": 0, "new": 0, "rows": []}
    existing = set()
    if store:
        existing = {r["incident_id"] for r in store.query(
            "SELECT incident_id FROM incidents WHERE database_name=?", (DATABASE_NAME,))}
    rows, new = [], []
    for y in years:   # insert year by year, so a long backfill keeps what it has read
        yr = [to_row(r) for r in collect([y], log)]
        yn = [r for r in yr if r["incident_id"] not in existing]
        if store and not dry_run and yn:
            store.execute_many([db.insert_sql(r) for r in yn])
        rows += yr
        new += yn
    log(f"{DATABASE_NAME}: {len(rows)} safety abstracts, {len(new)} new" + (" [dry run]" if dry_run else ""))
    return {"years": years, "found": len(rows), "new": len(new), "rows": new}


def main(argv=None):
    ap = argparse.ArgumentParser()
    ap.add_argument("--backfill", action="store_true")
    ap.add_argument("--years", type=int, nargs="*")
    ap.add_argument("--local")
    ap.add_argument("--dry-run", action="store_true")
    ap.add_argument("--dump")
    a = ap.parse_args(argv)
    years = list(range(FIRST_YEAR, date.today().year + 1)) if a.backfill else a.years
    store = None
    if not a.dry_run or a.local:
        from .store import connect
        store = connect(a.local)
    st = run(store, years, a.dry_run, monthly=not (a.backfill or a.years))
    if a.dump:
        json.dump(st["rows"], open(a.dump, "w"), indent=1, ensure_ascii=False)
    print(json.dumps({k: v for k, v in st.items() if k != "rows"}))


if __name__ == "__main__":
    main()
