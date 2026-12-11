"""Japan PMDA "医療機器不具合データベース" (JAMDER) -> shared `incidents` table (added 2026-12-09).

Terms (accepted by Thomas 2026-12-09, https://www.pmda.go.jp/safety/info-services/devices/0126.html):
free use; any service or publication built on it must cite "PMDA 医療機器不具合データベース (JAMDER)";
no heavy server load; serious new health-risk findings are to be reported to PMDA.

Search app (frameset, EUC-JP) on www.info.pmda.go.jp/asearch:
  POST /asearch/main?cmd=search  fugu=<text in device status / adverse event>, targetname=<device name>
      -> generic device names + case counts
  POST /asearch/main  scrid=SCR_CASE, genname=<generic name>, fugu=<same text filter>
      -> all cases for that generic name
Per case: fiscal year received (Apr-Mar), sex, age band, outcome, generic name, device status (short text),
patient adverse event (short text). No manufacturer, brand, exact date or case ID.

Kept: every case of the MR scanner generic names, plus cases of any device whose text mentions MRI/MR.
ID: PMDA-<fiscal year>-<sha1 of the case fields, 10 hex>[-<n> for identical-looking duplicates].
Rows go to the LLM queue ("Awaiting LLM Analysis"); text is Japanese.

Usage:
  python -m mri_pipeline.pmda_jamder                  # full scan (~20 requests, 2 s apart), insert-only
  python -m mri_pipeline.pmda_jamder --dry-run --dump rows.json
"""
from __future__ import annotations

import argparse
import hashlib
import html
import json
import os
import re
import subprocess
import tempfile
import time
import urllib.parse

from . import db

DATABASE_NAME = "Japan PMDA JAMDER (medical device malfunction reports)"
BASE = "https://www.info.pmda.go.jp/asearch"
LINK = BASE + "/jsp/menu_fuguai_base.jsp"
PAUSE = 2.5
DEVICE_TERMS = ["MR装置", "ＭＲ装置"]                       # scanner generic names
TEXT_TERMS = ["MRI", "ＭＲＩ", "MR", "ＭＲ", "磁気共鳴", "核磁気"]
MRI_TEXT = re.compile(r"MRI|ＭＲＩ|(?<![A-Za-z])MR(?![A-Za-z])|ＭＲ|磁気共鳴|核磁気")
MR_SCANNER = re.compile(r"MR装置|ＭＲ装置")


class Client:
    def __init__(self):
        self.jar = os.path.join(tempfile.mkdtemp(), "pmda_cookies.txt")
        self._curl(BASE + "/jsp/menu_fuguai_base.jsp", None)

    def _curl(self, url, form):
        cmd = ["curl", "-s", "-m", "120", "-b", self.jar, "-c", self.jar, url]
        if form is not None:
            cmd[1:1] = ["-X", "POST", "--data-binary", urllib.parse.urlencode(form, encoding="euc_jp")]
        for attempt in range(4):
            out = subprocess.run(cmd, capture_output=True).stdout.decode("euc_jp", "ignore")
            time.sleep(PAUSE)
            if out.strip() or form is None:
                return out
            time.sleep(10 * (attempt + 1))  # empty body = throttled; back off
        raise IOError(f"PMDA returned empty pages for {url}")

    def device_types(self, fugu="", name="") -> dict[str, int]:
        t = self._curl(BASE + "/main?cmd=search", {
            "nccharset": "8F114EE4", "scrid": "SCR_FIND", "pagec": "0", "targetname": name,
            "rdoWhichName": "name", "rdoMatch": "false", "fugu": fugu, "srtnendo": "2", "start": "1"})
        return {g: int(c) for g, c in re.findall(r"setdata\('([^']+)','(\d+)'\)", t)}

    def cases(self, genname: str, count: int, fugu="") -> list[dict]:
        t = self._curl(BASE + "/main", {
            "nccharset": "8EF76AE5", "targetname": genname, "company": "", "fugu": fugu, "scrid": "SCR_CASE",
            "genname": genname, "srtnendo": "1", "page_count": str(max(count, 25)), "start": "1",
            "listcount": str(count), "rdoWhichName": "name", "rdoMatch": "false"})
        i = t.find("で検索")
        txt = html.unescape(re.sub(r"<script.*?</script>", "", t[i:], flags=re.S | re.I))
        txt = re.sub(r"(\| ?)+", "|", re.sub(r"\s+", " ", re.sub(r"<[^>]+>", "|", txt)))
        out = []
        for chunk in txt.split("|報告年度|")[1:]:
            parts = [p.strip() for p in chunk.split("|")]
            rec = {"報告年度": parts[0]}
            for k in ("性別", "年齢", "転帰", "一般的名称", "医療機器の状況", "患者等の有害事象", "備考"):
                if k in parts:
                    j = parts.index(k)
                    rec[k] = parts[j + 1] if j + 1 < len(parts) else ""
            if re.fullmatch(r"\d{4}", rec["報告年度"]) and rec.get("一般的名称"):
                out.append(rec)
        return out


def to_row(rec: dict, ident: str) -> dict:
    A, NS = db.AWAITING, db.NOT_STATED
    fy = rec["報告年度"]
    labels = [("Fiscal year received by PMDA (Apr-Mar) / 報告年度", "報告年度"), ("Sex / 性別", "性別"),
              ("Age band / 年齢", "年齢"), ("Outcome / 転帰", "転帰"), ("Generic device name / 一般的名称", "一般的名称"),
              ("Device status / 医療機器の状況", "医療機器の状況"),
              ("Patient adverse event / 患者等の有害事象", "患者等の有害事象"), ("Remarks / 備考", "備考")]
    text = "\n".join(["Source: PMDA 医療機器不具合データベース (JAMDER), Japan. Short case line list, Japanese text.",
                      "No manufacturer, brand or exact date is published."]
                     + [f"{l}: {rec[k]}" for l, k in labels if rec.get(k)])
    row = {
        "incident_id": ident,
        "database_name": DATABASE_NAME,
        "database_identifier": ident.removeprefix("PMDA-"),
        "record_type": "Incident Report",
        "report_link": LINK,
        "incident_date": A, "incident_date_source": "Awaiting LLM",
        "date_reported": fy,  # fiscal year only (Apr fy .. Mar fy+1)
        "country": "JP", "country_source": "Original",
        "reported_event_type": "Malfunction report (不具合が疑われる症例)",
        "reported_device": rec["一般的名称"],
        "reported_manufacturer": NS,
        "device_code": NS,
        "mri_incident": A,
        "involved_device": A, "involved_device_source": "Awaiting LLM",
        "involved_manufacturer": A, "involved_manufacturer_source": "Awaiting LLM",
        "patient_outcome": A, "patient_outcome_source": "Awaiting LLM",
        "original_text": text,
    }
    for c in db.LLM_ONLY:
        row[c] = A
    return row


def collect(log=print) -> list[dict]:
    c = Client()
    jobs = {}  # (genname, fugu) -> count
    for name in DEVICE_TERMS:
        for g, n in c.device_types(name=name).items():
            jobs[(g, "")] = n
    for term in TEXT_TERMS:
        for g, n in c.device_types(fugu=term).items():
            if (g, "") not in jobs:
                jobs.setdefault((g, term), n)
    log(f"{len(jobs)} device/term lists to read")
    seen, rows = {}, []
    for (g, term), n in sorted(jobs.items()):
        for rec in c.cases(g, n, term):
            text = rec.get("医療機器の状況", "") + " " + rec.get("患者等の有害事象", "")
            if not (MR_SCANNER.search(rec["一般的名称"]) or MRI_TEXT.search(text)):
                continue
            key = "|".join(rec.get(k, "") for k in ("報告年度", "一般的名称", "性別", "年齢", "転帰",
                                                     "医療機器の状況", "患者等の有害事象"))
            if key in seen and term:  # same case reached through another text term
                continue
            seen[key] = seen.get(key, 0) + 1
            h = hashlib.sha1(key.encode()).hexdigest()[:10]
            ident = f"PMDA-{rec['報告年度']}-{h}" + (f"-{seen[key]}" if seen[key] > 1 else "")
            rows.append(to_row(rec, ident))
    return rows


def run(store=None, dry_run=False, log=print) -> dict:
    rows = collect(log)
    existing = set()
    if store:
        existing = {r["incident_id"] for r in store.query(
            "SELECT incident_id FROM incidents WHERE database_name=?", (DATABASE_NAME,))}
    new = [r for r in rows if r["incident_id"] not in existing]
    if store and not dry_run and new:
        store.execute_many([db.insert_sql(r) for r in new])
    log(f"{DATABASE_NAME}: {len(rows)} MRI rows, {len(new)} new")
    return {"mri_rows": len(rows), "new": len(new), "rows": rows}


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
