"""FDA medical device recalls (openFDA device/recall) -> shared `incidents` table (added 2026-12-10).

One row per recall EVENT (res_event_number); an event often covers many product numbers (Z-xxxx-yyyy),
which are listed in original_text. Kept: recalls of MR systems/coils/spectroscopy (product codes LNH, MOS,
LNI) and any recall whose product description or reason mentions MRI / magnetic resonance / MR conditional.
Recall class (I/II/III) comes from openFDA device/enforcement (2012+) where available.

Rows: record_type "Recall", database_name "FDA Medical Device Recalls (via openFDA device/recall)",
ids FDA-RECALL-<res_event_number>, link = FDA recall database page of the first product (cfRES id),
incident_date = recall initiation date (Original), date_reported = date posted, country US
(the recall is a US action; the recalling firm's country is in the text), LLM fields Awaiting LLM Analysis.

Insert-only. Monthly: `python -m mri_pipeline.fda_recall` re-reads all ~400 matching events (~5 requests)
and inserts new event numbers only (openFDA updates recall data weekly).
"""
from __future__ import annotations

import argparse
import json
import os
import time
from collections import defaultdict

import requests

from . import db

DATABASE_NAME = "FDA Medical Device Recalls (via openFDA device/recall)"
API = "https://api.fda.gov/device"
LINK = "https://www.accessdata.fda.gov/scripts/cdrh/cfdocs/cfRES/res.cfm?id={}"
QUERIES = [
    'product_code:(LNH OR MOS OR LNI)',
    'product_description:(MRI OR "magnetic resonance" OR "MR conditional" OR "MR safe" OR "MR unsafe")',
    'reason_for_recall:(MRI OR "magnetic resonance" OR "MR conditional" OR "MR environment")',
]
MRI_CODES = {"LNH", "MOS", "LNI"}

_s = requests.Session()
_s.headers["User-Agent"] = "mri-safety-pipeline/0.1"


def _get(endpoint, search, skip=0, limit=1000):
    p = {"search": search, "limit": limit, "skip": skip}
    if os.environ.get("OPENFDA_API_KEY"):
        p["api_key"] = os.environ["OPENFDA_API_KEY"]
    for attempt in range(5):
        r = _s.get(f"{API}/{endpoint}.json", params=p, timeout=120)
        time.sleep(0.5)
        if r.status_code == 404:          # openFDA: no matches
            return []
        if r.status_code == 429 or r.status_code >= 500:
            time.sleep(5 * (attempt + 1))
            continue
        r.raise_for_status()
        return r.json().get("results", [])
    raise IOError(f"openFDA {endpoint} failed")


def collect(log=print) -> dict[str, list[dict]]:
    events: dict[str, dict[str, dict]] = defaultdict(dict)
    for q in QUERIES:
        skip = 0
        while True:
            res = _get("recall", q, skip)
            for x in res:
                events[x["res_event_number"]][x["product_res_number"]] = x
            skip += 1000
            if len(res) < 1000:
                break
    log(f"FDA recalls: {len(events)} MRI-related recall events, {sum(map(len, events.values()))} products")
    return {k: sorted(v.values(), key=lambda x: x["product_res_number"]) for k, v in events.items()}


def classes(recall_numbers: list[str]) -> dict[str, str]:
    """recall number -> 'Class I/II/III' from device/enforcement (2012 onwards)."""
    out = {}
    for i in range(0, len(recall_numbers), 40):
        part = recall_numbers[i:i + 40]
        q = "recall_number:(" + " OR ".join(f'"{n}"' for n in part) + ")"
        for x in _get("enforcement", q, limit=1000):
            out[x["recall_number"]] = x.get("classification", "")
    return out


def _cut(s, n):
    s = (s or "").strip()
    return s if len(s) <= n else s[:n] + " [...]"


def to_row(event: str, prods: list[dict], cls: dict[str, str]) -> dict:
    A, NS = db.AWAITING, db.NOT_STATED
    p0 = prods[0]
    klass = sorted({cls[p["product_res_number"]] for p in prods if cls.get(p["product_res_number"])})
    codes = sorted({p.get("product_code") for p in prods if p.get("product_code")})
    firm = p0.get("recalling_firm") or NS
    lines = [
        f"FDA recall event {event}: {len(prods)} product(s)",
        f"Recalling firm: {firm}, {', '.join(x for x in (p0.get('city'), p0.get('state'), p0.get('country')) if x)}",
        f"Recall class: {', '.join(klass) or NS}",
        f"Status: {p0.get('recall_status') or NS}",
        f"Date initiated: {p0.get('event_date_initiated') or NS}; posted: {p0.get('event_date_posted') or NS}"
        + (f"; terminated: {p0['event_date_terminated']}" if p0.get("event_date_terminated") else ""),
        f"Root cause (FDA): {p0.get('root_cause_description') or NS}",
        f"Distribution: {_cut(p0.get('distribution_pattern'), 400) or NS}",
        "",
        f"Reason for recall: {p0.get('reason_for_recall') or NS}",
        "",
        f"Action: {_cut(p0.get('action'), 2500) or NS}",
        "",
        "Products:",
    ]
    for p in prods[:40]:
        lines.append(f"- {p['product_res_number']} ({p.get('product_code') or 'no code'}"
                     f"{', ' + cls[p['product_res_number']] if cls.get(p['product_res_number']) else ''}): "
                     f"{_cut(p.get('product_description'), 500)}"
                     f"{' | Quantity: ' + p['product_quantity'] if p.get('product_quantity') else ''}")
    if len(prods) > 40:
        lines.append(f"- ... and {len(prods) - 40} more products")
    devices = "; ".join(dict.fromkeys(_cut(p.get("product_description"), 120) for p in prods[:3]))
    row = {
        "incident_id": f"FDA-RECALL-{event}",
        "database_name": DATABASE_NAME,
        "database_identifier": event,
        "record_type": "Recall / FSN",  # Thomas 2026-12-10: one category for recalls and field safety notices
        "report_link": LINK.format(p0["cfres_id"]) if p0.get("cfres_id") else NS,
        "incident_date": p0.get("event_date_initiated") or A,
        "incident_date_source": "Original" if p0.get("event_date_initiated") else "Awaiting LLM",
        "date_reported": p0.get("event_date_posted") or p0.get("event_date_initiated") or NS,
        "country": "US", "country_source": "Original",
        "reported_event_type": f"Recall ({', '.join(klass)})" if klass else "Recall",
        "reported_device": devices or NS,
        "reported_manufacturer": firm,
        "device_code": ", ".join(codes) or NS,
        "mri_incident": A,
        "involved_device": A, "involved_device_source": "Awaiting LLM",
        "involved_manufacturer": A, "involved_manufacturer_source": "Awaiting LLM",
        "patient_outcome": A, "patient_outcome_source": "Awaiting LLM",
        "original_text": "\n".join(lines),
    }
    for c in db.LLM_ONLY:
        row[c] = A
    return row


def run(store=None, dry_run=False, log=print) -> dict:
    events = collect(log)
    existing = set()
    if store:
        existing = {r["database_identifier"] for r in store.query(
            "SELECT database_identifier FROM incidents WHERE database_name=?", (DATABASE_NAME,))}
    new = {k: v for k, v in events.items() if k not in existing}
    cls = classes([p["product_res_number"] for v in new.values() for p in v]) if new else {}
    rows = [to_row(k, v, cls) for k, v in new.items()]
    if store and not dry_run and rows:
        store.execute_many([db.insert_sql(r) for r in rows])
    log(f"{DATABASE_NAME}: {len(rows)} new recall events" + (" [dry run]" if dry_run else ""))
    return {"events": len(events), "new": len(rows), "rows": rows}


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
        json.dump(st["rows"], open(a.dump, "w"), indent=1)
    print(json.dumps({k: v for k, v in st.items() if k != "rows"}))


if __name__ == "__main__":
    main()
