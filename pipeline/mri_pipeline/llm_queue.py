"""Daily LLM job helpers, working directly on the database (Turso by default).

  python -m mri_pipeline.llm_queue status
  python -m mri_pipeline.llm_queue instructions
  python -m mri_pipeline.llm_queue next --n 100 --split 4 --out round_1.json
  python -m mri_pipeline.llm_queue apply --in results.json --model "claude-opus-5-5, Max plan"

Add --local <sqlite> to work on a local file instead of Turso.
"""
from __future__ import annotations

import argparse
import json

from . import db, store
from .classify import build_update, update_sql
from .llm import SYSTEM, Classification, report_block

FIELDS = ["incident_id", "database_name", "record_type", "reported_device", "reported_manufacturer", "device_code",
          "reported_event_type", "incident_date", "incident_date_source", "date_reported", "country", "country_source",
          "involved_device", "involved_device_source", "involved_manufacturer", "involved_manufacturer_source",
          "patient_outcome", "patient_outcome_source", "original_text", "text_basis"]


def main(argv=None):
    p = argparse.ArgumentParser()
    p.add_argument("cmd", choices=["status", "next", "apply", "instructions"])
    p.add_argument("--n", type=int, default=100)
    p.add_argument("--split", type=int, default=1)
    p.add_argument("--out")
    p.add_argument("--in", dest="inp")
    p.add_argument("--model", default="claude-opus-5-5, Max plan")
    p.add_argument("--local")
    a = p.parse_args(argv)
    if a.cmd == "instructions":
        print(SYSTEM)
        print("\nReturn per report:", json.dumps(Classification.model_json_schema()["properties"], indent=1))
        return
    st = store.connect(a.local)
    if a.cmd == "status":
        rows = st.query("SELECT mri_incident, count(*) n FROM incidents GROUP BY 1")
        print(json.dumps({r["mri_incident"]: r["n"] for r in rows}))
    elif a.cmd == "next":
        rows = st.query(f"SELECT {','.join(FIELDS)} FROM incidents WHERE mri_incident=? "
                        "ORDER BY date_reported LIMIT ?", (db.AWAITING, a.n))
        blocks = [report_block(r) for r in rows]
        base = a.out[:-5] if a.out.endswith(".json") else a.out
        size = -(-len(blocks) // max(a.split, 1)) if blocks else 0
        for k in range(max(a.split, 1)):
            part = blocks[k * size:(k + 1) * size]
            if part:
                name = a.out if a.split <= 1 else f"{base}_{k + 1}.json"
                with open(name, "w") as f:
                    json.dump(part, f, indent=1)
                print(f"{len(part)} reports written to {name}")
        if not blocks:
            print("0 reports awaiting analysis")
    elif a.cmd == "apply":
        results = [Classification.model_validate(x) for x in json.load(open(a.inp))]
        ids = [r.id for r in results]
        rows = {r["incident_id"]: r for r in st.query(
            f"SELECT {','.join(FIELDS)} FROM incidents WHERE incident_id IN ({','.join('?' * len(ids))})",
            tuple(ids))} if ids else {}
        stmts = [update_sql(build_update(rows[o.id], o, a.model)) for o in results if o.id in rows]
        st.execute_many(stmts)
        print(f"{len(stmts)} reports updated ({len(results) - len(stmts)} unknown ids skipped)")


if __name__ == "__main__":
    main()
