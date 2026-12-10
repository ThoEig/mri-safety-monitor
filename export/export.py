"""Nightly export: read the `incidents` table from Turso (HTTP API) and write
static JSON files for the dashboard. No database credentials reach the browser.

    TURSO_DATABASE_URL=... TURSO_AUTH_TOKEN=... python export/export.py site/data
    python export/export.py site/data --local incidents.sqlite   # from a SQLite copy

Output:
    incidents.json   one compact, dictionary-encoded record per incident (no original text)
    text/NNN.json    original report text + LLM rationale, in shards of SHARD rows
    meta.json        export time, counts per source
"""
from __future__ import annotations

import argparse
import base64
import datetime as dt
import json
import os
import re
import shutil
import sqlite3
import sys
import time
from pathlib import Path

import requests

from manufacturers import canonical_manufacturer

SHARD = 400
PAGE = 1000

COLS = [
    "incident_id", "database_name", "database_identifier", "record_type", "report_link", "link_verified",
    "incident_date", "incident_date_source", "date_reported", "country", "country_source",
    "reported_event_type", "reported_device", "reported_manufacturer", "device_code", "mri_incident",
    "involved_device", "involved_device_source", "involved_manufacturer", "involved_manufacturer_source",
    "category", "device_class", "device_class_source", "area_of_use", "area_of_use_source", "incident_category", "patient_outcome", "patient_outcome_source",
    "event_timing", "field_strength_tesla", "body_region", "llm_summary", "llm_rationale", "llm_model",
    "llm_analysed_at",
    # scientific publications only (record_type "Scientific Publication")
    "study_type", "doi", "authors", "journal", "text_basis",
    # linked records (linking.py): ids of records that very likely describe the same incident / field action
    "linked_records", "linked_rationale",
]
PUBLICATION = "Scientific Publication"
# Thomas 2026-12-10: recalls and field safety notices are one category on the dashboard (DB keeps both values)
RECORD_TYPE_SHOWN = {"Recall": "Recall / FSN", "Field Safety Notice": "Recall / FSN"}
TEXT_COLS = ["original_text", "llm_rationale"]

# Short display names for the source databases. New sources fall back to their full name.
SOURCE_SHORT = [
    (r"^FDA MAUDE", "FDA MAUDE (US)"),
    (r"^UK MHRA", "MHRA (UK)"),
    (r"^Swissmedic", "Swissmedic (CH)"),
    (r"^BfArM", "BfArM (DE)"),
    (r"^IGJ", "IGJ (NL)"),
    (r"^ANSM", "ANSM (FR)"),
    (r"^HPRA", "HPRA (IE)"),
    (r"^Brazil ANVISA", "ANVISA (BR)"),
    (r"^Health Canada", "Health Canada (CA)"),
    (r"^Japan PMDA JAMDER", "PMDA JAMDER (JP)"),
    (r"^PubMed", "PubMed (literature)"),
    (r"^ISMRM", "ISMRM abstracts (literature)"),
    (r"^FDA Medical Device Recalls", "FDA Recalls (US)"),
]

AWAIT = "Awaiting LLM Analysis"
EMPTY = {None, "", "None", "Not Stated", "N/A", "n/a", AWAIT, "Unknown", "UNKNOWN", "NI", "NA"}


# ---------------------------------------------------------------- database access
def _val(c):
    t = c.get("type")
    if t == "null":
        return None
    if t == "integer":
        return int(c["value"])
    if t == "float":
        return float(c["value"])
    if t == "blob":
        return base64.b64decode(c["base64"])
    return c.get("value")


def _tidy(v):
    """Forgive common copy-paste slips in secrets: NAME=value, quotes, surrounding whitespace."""
    v = v.strip()
    v = re.sub(r"^(export\s+)?TURSO_[A-Z_]+\s*=\s*", "", v)
    return v.strip().strip("'\"").strip()


class Turso:
    def __init__(self, url, token):
        url, token = _tidy(url), _tidy(token)
        if token.lower().startswith("bearer"):
            token = token[6:]
        token = re.sub(r"\s+", "", token)            # JWTs never contain whitespace
        if token.count(".") != 2:
            print("warning: TURSO_AUTH_TOKEN does not look like a JWT (expected 3 dot-separated parts)", file=sys.stderr)
        url = url.replace("libsql://", "https://")
        if "://" not in url:
            url = "https://" + url          # accept a bare hostname too
        self.url = url.rstrip("/") + "/v2/pipeline"
        self.s = requests.Session()
        self.s.headers["Authorization"] = f"Bearer {token}"

    def query(self, sql, args=()):
        body = {"requests": [
            {"type": "execute", "stmt": {"sql": sql, "args": [
                {"type": "integer", "value": str(a)} if isinstance(a, int) else {"type": "text", "value": str(a)}
                for a in args]}},
            {"type": "close"}]}
        for attempt in range(6):
            try:
                r = self.s.post(self.url, json=body, timeout=300)
                if r.status_code == 429 or r.status_code >= 500:
                    raise IOError(f"HTTP {r.status_code}")
                r.raise_for_status()
                break
            except (IOError, requests.RequestException):
                if attempt == 5:
                    raise
                time.sleep(5 * (attempt + 1))
        res = r.json()["results"][0]
        if res["type"] != "ok":
            raise RuntimeError(res.get("error"))
        result = res["response"]["result"]
        cols = [c["name"] for c in result["cols"]]
        return [dict(zip(cols, (_val(c) for c in row))) for row in result["rows"]]


class Local:
    def __init__(self, path):
        self.con = sqlite3.connect(path)
        self.con.row_factory = sqlite3.Row

    def query(self, sql, args=()):
        return [dict(r) for r in self.con.execute(sql, args)]


def fetch_all(db):
    cols = ", ".join(COLS + ["original_text"])
    rows, last = [], 0
    while True:
        page = db.query(f"SELECT rowid AS _rid, {cols} FROM incidents WHERE rowid > ? ORDER BY rowid LIMIT ?",
                        (last, PAGE))
        if not page:
            return rows
        rows += page
        last = page[-1]["_rid"]
        print(f"  fetched {len(rows)}", file=sys.stderr)


# ---------------------------------------------------------------- shaping
def clean(v):
    if v is None:
        return None
    v = str(v).strip()
    return None if v in ("", "None") else v


def year_of(s):
    m = re.match(r"^(\d{4})", s or "")
    if not m:
        return None
    y = int(m.group(1))
    return y if 1980 <= y <= dt.date.today().year else None


def short_source(name):
    for pat, short in SOURCE_SHORT:
        if re.search(pat, name or ""):
            return short
    return name or "Unknown source"


def status_of(r):
    m = r["mri_incident"]
    if m == "Yes":
        return "MRI-related"
    if m == "No":
        return "Not MRI-related"
    return "Awaiting LLM analysis"


def hazard_of(r):
    v = r["incident_category"]
    if v == AWAIT:
        return "Awaiting LLM analysis"
    if v in ("Heating", "Malfunction", "Mechanical (Force/Torque)", "Others"):
        return v
    return "Not classified"


def implant_of(r):
    v = r["device_class"]
    if v == AWAIT:
        return "Awaiting LLM analysis"
    if v in ("Active Implant", "Non-Active Implant"):
        return "Implant"
    if v in ("Active Non-Implanted", "Non-Active Non-Implanted"):
        return "Non-implant"
    return "No device involved"


def norm(v, missing):
    if v == AWAIT:
        return "Awaiting LLM analysis"
    if v in (None, "n/a", "N/A", "Not Stated", "Unknown"):
        return missing
    return v


def study_of(r):
    if r["record_type"] != PUBLICATION:
        return "Not a publication"
    v = r.get("study_type")
    if v == AWAIT:
        return "Awaiting LLM analysis"
    return v if v not in EMPTY else "Not classified"


def title_of(r):
    if r["record_type"] != PUBLICATION:
        return None
    m = re.match(r"Title: (.*)", r.get("original_text") or "")
    return m.group(1).strip() if m else None


def build(rows):
    dicts: dict[str, list] = {}
    index: dict[str, dict] = {}

    def enc(field, value):
        value = value if value is not None else "Not stated"
        d = index.setdefault(field, {})
        if value not in d:
            d[value] = len(d)
            dicts.setdefault(field, []).append(value)
        return d[value]

    # newest first, so the list's default order and the text shards line up
    def sort_key(r):
        return (r.get("date_reported") or r.get("incident_date") or "", r["incident_id"])
    rows.sort(key=sort_key, reverse=True)

    out, texts = [], []
    for i, r in enumerate(rows):
        r = {k: clean(v) for k, v in r.items()}
        inv_m = r["involved_manufacturer"]
        rep_m = r["reported_manufacturer"]
        if inv_m not in EMPTY:
            manu_raw, manu_src = inv_m, r["involved_manufacturer_source"] or "LLM"
        elif r["involved_manufacturer"] == "N/A" and r["category"] == "Scanner-Based Incident Only":
            manu_raw, manu_src = None, "n/a"
        elif rep_m not in EMPTY and r["mri_incident"] == AWAIT:
            manu_raw, manu_src = rep_m, "As reported (awaiting LLM)"
        else:
            manu_raw, manu_src = None, "n/a"
        if r["category"] == "Scanner-Based Incident Only":
            manu = "No device involved (scanner only)"
        else:
            manu = canonical_manufacturer(manu_raw) if manu_raw else "Not stated"

        device = r["involved_device"] if r["involved_device"] not in EMPTY else (
            r["reported_device"] if r["reported_device"] not in EMPTY else None)

        country = r["country"]
        if country in (None, "None", "Not Stated", "Unknown"):
            country = "Not stated"
        elif country == AWAIT:
            country = "Awaiting LLM analysis"

        ey = year_of(r["incident_date"])
        ry = year_of(r["date_reported"])
        out.append([
            r["incident_id"],                                    # 0 id
            enc("source", short_source(r["database_name"])),     # 1
            enc("recordType", RECORD_TYPE_SHOWN.get(r["record_type"], r["record_type"])),  # 2
            r["incident_date"] if r["incident_date"] not in EMPTY else None,  # 3 incident date
            ey or ry,                                            # 4 year (event, else reported)
            r["date_reported"],                                  # 5
            enc("country", country),                             # 6
            enc("manufacturer", manu),                           # 7
            manu_raw,                                            # 8 manufacturer as named
            device,                                              # 9
            enc("status", status_of(r)),                         # 10
            enc("category", r["category"] if r["category"] not in (AWAIT, "n/a", None) else (
                "Awaiting LLM analysis" if r["category"] == AWAIT else "Not classified")),  # 11
            enc("deviceClass", {AWAIT: "Awaiting LLM analysis", "N/A": "No device (scanner only)"}.get(
                r["device_class"], r["device_class"] if r["device_class"] not in ("n/a", None) else "Not classified")),  # 12
            enc("implant", implant_of(r)),                       # 13
            enc("hazard", hazard_of(r)),                         # 14
            enc("outcome", norm(r["patient_outcome"], "Unknown")),  # 15
            enc("timing", norm(r["event_timing"], "Not stated")),  # 16
            r["llm_summary"] if r["llm_summary"] not in (AWAIT, "n/a") else None,  # 17
            r["report_link"],                                    # 18
            r["database_identifier"],                            # 19
            enc("area", {AWAIT: "Awaiting LLM analysis", "N/A": "No medical device"}.get(
                r["area_of_use"], r["area_of_use"] if r["area_of_use"] not in ("n/a", None) else "Not classified")),  # 20
            enc("studyType", study_of(r)),                       # 21
            title_of(r),                                         # 22 paper title (publications only)
            [x for x in (r.get("linked_records") or "").split("; ") if x] or None,  # 23 linked record ids
        ])
        extras = ({k: r[k] for k in (
                "database_name", "reported_event_type", "reported_device", "device_code",
                "incident_date_source", "country_source", "involved_device_source", "device_class_source", "area_of_use_source",
                "patient_outcome_source", "field_strength_tesla", "body_region",
                "llm_model", "llm_analysed_at", "link_verified",
                "doi", "authors", "journal", "text_basis", "linked_rationale", "record_type") if r.get(k) not in (None, AWAIT, "Not Stated")}
            | {"manufacturer_source": manu_src})
        texts.append([r.get("original_text"), r["llm_rationale"] if r["llm_rationale"] not in (AWAIT, "n/a") else None, extras])
    return dicts, out, texts


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("out")
    ap.add_argument("--local")
    a = ap.parse_args()
    if a.local:
        db = Local(a.local)
    else:
        url, token = os.environ.get("TURSO_DATABASE_URL"), os.environ.get("TURSO_AUTH_TOKEN")
        if not (url and token):
            sys.exit("Set TURSO_DATABASE_URL and TURSO_AUTH_TOKEN, or pass --local")
        db = Turso(url, token)

    rows = fetch_all(db)
    dicts, recs, texts = build(rows)

    out = Path(a.out)
    out.mkdir(parents=True, exist_ok=True)
    tdir = out / "text"
    if tdir.exists():
        shutil.rmtree(tdir)
    tdir.mkdir()
    for s in range(0, len(texts), SHARD):
        (tdir / f"{s // SHARD:04d}.json").write_text(json.dumps(texts[s:s + SHARD], ensure_ascii=False, separators=(",", ":")))

    now = dt.datetime.now(dt.timezone.utc).replace(microsecond=0).isoformat()
    (out / "incidents.json").write_text(json.dumps(
        {"version": 1, "exported": now, "shard": SHARD, "dicts": dicts, "rows": recs},
        ensure_ascii=False, separators=(",", ":")))
    per_source = {}
    for r in recs:
        per_source[dicts["source"][r[1]]] = per_source.get(dicts["source"][r[1]], 0) + 1
    (out / "meta.json").write_text(json.dumps({"exported": now, "rows": len(recs), "sources": per_source}, indent=1))
    print(f"wrote {len(recs)} incidents, {len(texts) // SHARD + 1} text shards to {out}", file=sys.stderr)


if __name__ == "__main__":
    main()
