"""Linked records: strictly flag records that very likely describe the SAME incident / field action / study
(added 2026-12-10, Thomas: "be really strict, in case of any doubt keep the incidents or recalls separate").

Nothing is merged or deleted (insert-only). A confirmed pair writes each other's id into
incidents.linked_records ("ID1; ID2") and a one-line reason into incidents.linked_rationale.

Two stages:
 1. candidates  (rules, no LLM): only analysed MRI-related rows (mri_incident = Yes). Blocking keys:
    - incident <-> incident (any databases; also MAUDE duplicates from manufacturer + user facility):
      same normalised manufacturer, same full event date (YYYY-MM-DD), same incident category,
      overlapping device words.
    - field action <-> field action (FDA recall / FSNs of MHRA, Swissmedic, BfArM, IGJ, ANSM, HPRA), different
      databases: same manufacturer, dates within 180 days, overlapping device words.
    - published case (Case Report / Case Series) <-> incident report: same manufacturer, overlapping device
      words, same incident category, published 0-4 years after the event, same country if both known.
    - publication <-> publication (ISMRM abstract later in PubMed): titles mostly the same words, <= 3 years.
    At most 5 candidates per record (best scores). Pairs go to table link_candidates, each checked once.
 2. LLM verdict, strict (LINK_SYSTEM): "same" only when the two records clearly describe one event / one
    field action / one study; anything else is "different" or "unsure", and only "same" links rows.
    Runs on Gemini (free tier) at the start of every llm_gemini run (cheap, a few requests), or by Claude:
      python -m mri_pipeline.linking next --n 40 --out pairs.json   ->  answers  ->  apply --in verdicts.json

Usage:
  python -m mri_pipeline.linking candidates           # find new candidate pairs (full scan ~20 s)
  python -m mri_pipeline.linking status
  python -m mri_pipeline.linking gemini --max-seconds 120
"""
from __future__ import annotations

import argparse
import json
import re
import time
from collections import defaultdict
from datetime import date

from . import db, store as store_mod
from .manufacturers import normalize

LINK_COLUMNS = ["linked_records", "linked_rationale"]
TABLE = ("CREATE TABLE IF NOT EXISTS link_candidates (pair_key TEXT PRIMARY KEY, a TEXT, b TEXT, kind TEXT, "
         "score REAL, reason TEXT, status TEXT, rationale TEXT, model TEXT, checked_at TEXT)")
META = "CREATE TABLE IF NOT EXISTS link_meta (k TEXT PRIMARY KEY, v TEXT)"
AWAIT = "Awaiting LLM"
FIELD_ACTION = {"Recall / FSN", "Recall", "Field Safety Notice"}
PUB = "Scientific Publication"
MAX_PER_RECORD = 5

COLS = ["incident_id", "database_name", "database_identifier", "record_type", "incident_date", "date_reported",
        "country", "involved_manufacturer", "reported_manufacturer", "involved_device", "reported_device",
        "device_class", "incident_category", "patient_outcome", "event_timing", "body_region",
        "field_strength_tesla", "study_type", "llm_summary", "report_link"]

STOP = set("""the a an of and or for with to in on at by from mri mr system systems device devices model models
inc incorporated corp corporation co company ltd limited llc gmbh ag sa bv nv plc medical healthcare health care
technologies technology international usa us group holdings solutions products not stated unknown n/a scanner
""".split())


def ensure_schema(st):
    cols = {r["name"] for r in st.query("PRAGMA table_info(incidents)")}
    for c in LINK_COLUMNS:
        if c not in cols:
            st.query(f"ALTER TABLE incidents ADD COLUMN {c} TEXT")
    st.query(TABLE)
    st.query(META)


def words(s) -> set[str]:
    return {w for w in re.findall(r"[a-z0-9]+", (s or "").lower()) if len(w) > 2 and w not in STOP}


def firm(r) -> str:
    m = r.get("involved_manufacturer")
    if m in db.EMPTY or m in ("N/A", "n/a"):
        m = r.get("reported_manufacturer") if r.get("record_type") in FIELD_ACTION else None
    if m in db.EMPTY or m in (None, "N/A", "n/a"):
        return ""
    m = normalize(m)
    w = [x for x in re.findall(r"[a-z0-9]+", m.lower()) if x not in STOP and len(x) > 1]
    return w[0] if w else ""


def ymd(s) -> date | None:
    m = re.match(r"^(\d{4})-(\d{2})-(\d{2})", s or "")
    if not m:
        return None
    try:
        return date(int(m[1]), int(m[2]), int(m[3]))
    except ValueError:
        return None


def jacc(a: set, b: set) -> float:
    return len(a & b) / len(a | b) if a and b else 0.0


def kind_of(r) -> str:
    if r["record_type"] == PUB:
        return "pub"
    if r["record_type"] in FIELD_ACTION:
        return "action"
    return "incident"


def find_candidates(rows: list[dict]) -> list[dict]:
    for r in rows:
        r["_firm"], r["_k"] = firm(r), kind_of(r)
        r["_dev"] = words(f"{r.get('involved_device') or ''} {r.get('reported_device') or ''}")
        r["_d"] = ymd(r.get("incident_date"))
        r["_rd"] = ymd(r.get("date_reported")) or r["_d"]
    out = []
    by_firm = defaultdict(list)
    for r in rows:
        if r["_firm"]:
            by_firm[r["_firm"]].append(r)
    for f, grp in by_firm.items():
        inc = [r for r in grp if r["_k"] == "incident" and r["_d"]]
        by_date = defaultdict(list)
        for r in inc:
            by_date[r["_d"]].append(r)
        for d, same in by_date.items():
            for i in range(len(same)):
                for j in range(i + 1, len(same)):
                    a, b = same[i], same[j]
                    if a["incident_category"] != b["incident_category"]:
                        continue
                    s = jacc(a["_dev"], b["_dev"])
                    if s >= 0.25 and (a["country"] == b["country"] or db.NOT_STATED in (a["country"], b["country"])):
                        out.append(("incident", a, b, 1 + s, f"same maker {f}, same event date {d}, same category"))
        acts = [r for r in grp if r["_k"] == "action" and r["_rd"]]
        for i in range(len(acts)):
            for j in range(i + 1, len(acts)):
                a, b = acts[i], acts[j]
                if a["database_name"] == b["database_name"] or abs((a["_rd"] - b["_rd"]).days) > 180:
                    continue
                s = jacc(a["_dev"], b["_dev"])
                if s >= 0.25:
                    out.append(("action", a, b, s, f"same maker {f}, field actions {abs((a['_rd'] - b['_rd']).days)} days apart"))
        cases = [r for r in grp if r["_k"] == "pub" and r.get("study_type") in ("Case Report", "Case Series") and r["_rd"]]
        for p in cases:
            for r in inc:
                lag = (p["_rd"] - r["_d"]).days
                if not (0 <= lag <= 4 * 365) or p["incident_category"] != r["incident_category"]:
                    continue
                if p["country"] not in (db.NOT_STATED, r["country"]) and r["country"] != db.NOT_STATED:
                    continue
                s = jacc(p["_dev"], r["_dev"])
                if s >= 0.3:
                    out.append(("case-report", p, r, s, f"same maker {f}, published {lag // 30} months after the event"))
    # publication <-> publication (same study as ISMRM abstract and PubMed paper), by title words
    pubs = [r for r in rows if r["_k"] == "pub"]
    tw = {r["incident_id"]: words(r.get("_title_text")) for r in pubs}
    idx = defaultdict(list)
    for r in pubs:
        if not r["incident_id"].startswith("ISMRM-"):
            for w in tw[r["incident_id"]]:
                idx[w].append(r)
    for r in pubs:
        if not r["incident_id"].startswith("ISMRM-"):
            continue
        cnt, objs = defaultdict(int), {}
        for w in tw[r["incident_id"]]:
            if len(idx[w]) < 300:
                for o in idx[w]:
                    cnt[o["incident_id"]] += 1
                    objs[o["incident_id"]] = o
        for oid, k in cnt.items():
            if k < 4:
                continue
            o = objs[oid]
            s = jacc(tw[r["incident_id"]], tw[oid])
            if s >= 0.55 and r["_rd"] and o["_rd"] and -365 <= (o["_rd"] - r["_rd"]).days <= 3 * 365:
                out.append(("publication", r, o, s, "same study title words (abstract and paper)"))
    # keep the best MAX_PER_RECORD per record
    out.sort(key=lambda x: -x[3])
    per = defaultdict(int)
    res = []
    for kind, a, b, s, why in out:
        if per[a["incident_id"]] >= MAX_PER_RECORD or per[b["incident_id"]] >= MAX_PER_RECORD:
            continue
        per[a["incident_id"]] += 1
        per[b["incident_id"]] += 1
        x, y = sorted((a["incident_id"], b["incident_id"]))
        res.append({"pair_key": f"{x}|{y}", "a": x, "b": y, "kind": kind, "score": round(s, 3), "reason": why})
    return res


def cmd_candidates(st, log=print) -> int:
    ensure_schema(st)
    rows, last = [], ""
    while True:
        page = st.query(f"SELECT {','.join(COLS)}, CASE WHEN record_type=? THEN substr(original_text,1,400) END AS _t "
                        "FROM incidents WHERE mri_incident='Yes' AND incident_id > ? ORDER BY incident_id LIMIT 5000",
                        (PUB, last))
        if not page:
            break
        rows += page
        last = page[-1]["incident_id"]
    for r in rows:
        m = re.match(r"Title: (.*)", r.get("_t") or "")
        r["_title_text"] = m.group(1) if m else ""
    cands = find_candidates(rows)
    known = {r["pair_key"] for r in st.query("SELECT pair_key FROM link_candidates")}
    new = [c for c in cands if c["pair_key"] not in known]
    st.execute_many([("INSERT INTO link_candidates (pair_key,a,b,kind,score,reason,status) VALUES (?,?,?,?,?,?,?) "
                      "ON CONFLICT(pair_key) DO NOTHING",
                      (c["pair_key"], c["a"], c["b"], c["kind"], c["score"], c["reason"], AWAIT)) for c in new])
    st.query("INSERT INTO link_meta (k,v) VALUES ('candidates_at',?) ON CONFLICT(k) DO UPDATE SET v=excluded.v", (db.now(),))
    log(f"linking: {len(rows)} MRI-related records, {len(cands)} candidate pairs, {len(new)} new")
    return len(new)


# ---------------------------------------------------------------- LLM verdict
LINK_SYSTEM = """You check pairs of records from MRI safety databases (regulator incident reports, recalls,
field safety notices, scientific publications) and decide whether BOTH records describe the SAME thing:
- two incident reports / a published case and an incident report: the same single event (same patient,
  same exam, same device, same date) reported twice, e.g. by the manufacturer and the hospital, or
  published as a case report after being reported to a regulator;
- two field actions (recall / field safety notice): the same corrective action by the same manufacturer for
  the same problem in the same products, published by two regulators;
- two publications: the same study (a conference abstract and the later journal paper).
Be very strict. Answer "same" ONLY when the details clearly match and nothing contradicts (dates, device
model, manufacturer, patient details, outcome, problem). Similar events with the same device type are NOT
the same. A recall and a later, different recall of the same product are NOT the same. If anything is
missing, vague or only plausibly the same, answer "unsure". Contradicting details -> "different".
Return a JSON array, one object per pair: {"pair": <pair key>, "verdict": "same" | "different" | "unsure",
"rationale": "<one sentence naming the matching or contradicting details>"}."""


def pair_block(c, recs) -> dict:
    def rec(i):
        r = recs.get(i) or {}
        t = (r.get("original_text") or "")
        return {k: r.get(k) for k in ("incident_id", "database_name", "record_type", "incident_date", "date_reported",
                                      "country", "involved_manufacturer", "reported_manufacturer", "involved_device",
                                      "reported_device", "incident_category", "patient_outcome", "study_type",
                                      "llm_summary")} | {"text": t[:3000]}
    return {"pair": c["pair_key"], "candidate_reason": c["reason"], "record_1": rec(c["a"]), "record_2": rec(c["b"])}


def load_pairs(st, n):
    cands = st.query("SELECT pair_key,a,b,kind,reason FROM link_candidates WHERE status=? ORDER BY score DESC LIMIT ?",
                     (AWAIT, n))
    ids = sorted({c["a"] for c in cands} | {c["b"] for c in cands})
    recs = {}
    for i in range(0, len(ids), 100):
        part = ids[i:i + 100]
        for r in st.query(f"SELECT {','.join(COLS)}, original_text FROM incidents WHERE incident_id IN "
                          f"({','.join('?' * len(part))})", tuple(part)):
            recs[r["incident_id"]] = r
    return cands, recs


def apply_verdicts(st, verdicts: list[dict], model: str) -> dict:
    ensure_schema(st)
    cands = {c["pair_key"]: c for c in st.query("SELECT pair_key,a,b FROM link_candidates WHERE pair_key IN (%s)" %
                                                ",".join("?" * len(verdicts)), tuple(v["pair"] for v in verdicts))} if verdicts else {}
    stmts, n_same = [], 0
    links = defaultdict(list)
    for v in verdicts:
        c = cands.get(v.get("pair"))
        verdict = (v.get("verdict") or "").lower()
        if not c or verdict not in ("same", "different", "unsure"):
            continue
        status = {"same": "Same", "different": "Different", "unsure": "Unsure"}[verdict]
        stmts.append(("UPDATE link_candidates SET status=?, rationale=?, model=?, checked_at=? WHERE pair_key=?",
                      (status, (v.get("rationale") or "")[:500], model, db.now(), c["pair_key"])))
        if status == "Same":
            n_same += 1
            links[c["a"]].append((c["b"], v.get("rationale") or ""))
            links[c["b"]].append((c["a"], v.get("rationale") or ""))
    st.execute_many(stmts)
    if links:
        cur = {r["incident_id"]: r for r in st.query(
            "SELECT incident_id, linked_records, linked_rationale FROM incidents WHERE incident_id IN (%s)" %
            ",".join("?" * len(links)), tuple(links))}
        upd = []
        for i, add in links.items():
            have = [x for x in (cur.get(i, {}).get("linked_records") or "").split("; ") if x]
            why = [x for x in (cur.get(i, {}).get("linked_rationale") or "").split(" || ") if x]
            for other, r in add:
                if other not in have:
                    have.append(other)
                    why.append(f"{other}: {r}"[:400])
            upd.append(("UPDATE incidents SET linked_records=?, linked_rationale=? WHERE incident_id=?",
                        ("; ".join(have), " || ".join(why), i)))
        st.execute_many(upd)
    return {"checked": len(stmts), "same": n_same}


def cmd_gemini(st, max_seconds=120, log=print) -> dict:
    """Strict verdicts with the Gemini free tier (same model chain as llm_gemini)."""
    import requests
    from .llm_gemini import API, MODEL_CHAIN, MIN_INTERVAL_S, _headers
    ensure_schema(st)
    t0, total = time.monotonic(), {"checked": 0, "same": 0}
    for model in MODEL_CHAIN:
        while time.monotonic() - t0 < max_seconds:
            cands, recs = load_pairs(st, 6)
            if not cands:
                log(f"linking: no pairs awaiting a verdict ({total})")
                return total
            prompt = "Pairs:\n" + json.dumps([pair_block(c, recs) for c in cands], ensure_ascii=False)
            body = {"systemInstruction": {"parts": [{"text": LINK_SYSTEM}]},
                    "contents": [{"role": "user", "parts": [{"text": prompt}]}],
                    "generationConfig": {"responseMimeType": "application/json", "temperature": 0}}
            time.sleep(MIN_INTERVAL_S)
            try:
                r = requests.post(f"{API}/models/{model}:generateContent", headers=_headers(), json=body, timeout=240)
            except requests.RequestException as e:
                log(f"  {model}: {str(e)[:100]}")
                break
            if r.status_code != 200:
                log(f"  {model}: HTTP {r.status_code} {r.text[:150]}")
                break   # quota or overload: next model
            try:
                data = json.loads(r.json()["candidates"][0]["content"]["parts"][0]["text"])
                data = data if isinstance(data, list) else next(v for v in data.values() if isinstance(v, list))
            except Exception as e:
                log(f"  {model}: unparsable answer {str(e)[:100]}")
                break
            res = apply_verdicts(st, data, f"{model}, Gemini free tier, link prompt v1")
            total = {k: total[k] + res[k] for k in total}
            if not res["checked"]:
                break
    log(f"linking (Gemini): {total}")
    return total


def maybe_run_for_gemini(st, log=print):
    """Called by llm_gemini run: new candidates at most every 3 h, then up to 90 s of verdicts."""
    try:
        ensure_schema(st)
        last = st.query("SELECT v FROM link_meta WHERE k='candidates_at'")
        if not last or time.time() - time.mktime(time.strptime(last[0]["v"][:19], "%Y-%m-%dT%H:%M:%S")) > 3 * 3600:
            cmd_candidates(st, log)
        cmd_gemini(st, 90, log)
    except Exception as e:   # linking must never block the classification run
        log(f"linking skipped: {str(e)[:200]}")


def main(argv=None):
    p = argparse.ArgumentParser()
    p.add_argument("cmd", choices=["candidates", "status", "next", "apply", "gemini"])
    p.add_argument("--n", type=int, default=40)
    p.add_argument("--out")
    p.add_argument("--in", dest="inp")
    p.add_argument("--model", default="claude-opus-5-5, Max plan, link prompt v1")
    p.add_argument("--max-seconds", type=int, default=120)
    p.add_argument("--local")
    a = p.parse_args(argv)
    st = store_mod.connect(a.local)
    if a.cmd == "candidates":
        cmd_candidates(st)
    elif a.cmd == "status":
        ensure_schema(st)
        print(json.dumps({r["kind"] + " / " + r["status"]: r["n"] for r in st.query(
            "SELECT kind, status, count(*) n FROM link_candidates GROUP BY 1,2")}, indent=1))
    elif a.cmd == "next":
        cands, recs = load_pairs(st, a.n)
        print(LINK_SYSTEM if not a.out else "")
        json.dump([pair_block(c, recs) for c in cands], open(a.out, "w"), indent=1, ensure_ascii=False)
        print(f"{len(cands)} pairs written to {a.out}")
    elif a.cmd == "apply":
        print(json.dumps(apply_verdicts(st, json.load(open(a.inp)), a.model)))
    elif a.cmd == "gemini":
        cmd_gemini(st, a.max_seconds)


if __name__ == "__main__":
    main()
