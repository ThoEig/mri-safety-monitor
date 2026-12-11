"""Backlog analysis with Google's Gemini API (free tier). Same prompt (llm.SYSTEM) and output fields as the
Claude run; results are written with classify.build_update, model label "<model>, Gemini free tier".

Thomas (2026-12-09) accepted that Google may use the data on the free tier.

Works from the NEWEST awaiting report backwards (the nightly Claude run works oldest-first), and only
writes rows that are still "Awaiting LLM Analysis", so the two runs never overwrite each other.

Key: env GEMINI_API_KEY, or a network secret for generativelanguage.googleapis.com (header x-goog-api-key)
that the proxy adds itself.

  python -m mri_pipeline.llm_gemini models                    # list models the key can use
  python -m mri_pipeline.llm_gemini run --max-seconds 540     # analyse until time/quota is used up (MODEL_CHAIN)
  python -m mri_pipeline.llm_gemini compare --n 30            # re-analyse Claude-done rows, write nothing, diff
"""
from __future__ import annotations

import argparse
import json
import os
import re
import time

import requests

from . import db, store
from .classify import build_update, update_sql
from .llm import SYSTEM, Classification, report_block
from .llm_queue import FIELDS

API = "https://generativelanguage.googleapis.com/v1beta"
DEFAULT_MODEL = os.environ.get("GEMINI_MODEL", "")  # empty -> newest flash-lite the key can use
BATCH = 8               # reports per request
MIN_INTERVAL_S = 4.5    # ~13 requests/minute, under the free-tier 15 RPM for Flash-Lite
COMPARE_FIELDS = ["is_mri_safety_incident", "category", "device_class", "incident_category",
                  "patient_outcome", "event_timing"]


class DailyQuota(Exception):
    pass


class Unavailable(Exception):
    pass


# Tried in this order; on daily quota or a model that stays overloaded, the run moves to the next one.
# Every row records the model that analysed it.
MODEL_CHAIN = ["gemini-4-hydrogen", "gemini-3.5-flash-lite", "gemini-3.1-flash-lite"]


def _headers():
    h = {"Content-Type": "application/json"}
    if os.environ.get("GEMINI_API_KEY"):
        h["x-goog-api-key"] = os.environ["GEMINI_API_KEY"]
    return h


def list_models() -> list[str]:
    r = requests.get(f"{API}/models?pageSize=200", headers=_headers(), timeout=60)
    r.raise_for_status()
    return [m["name"].split("/", 1)[1] for m in r.json().get("models", [])
            if "generateContent" in m.get("supportedGenerationMethods", [])]


def pick_model() -> str:
    if DEFAULT_MODEL:
        return DEFAULT_MODEL
    names = [n for n in list_models() if "flash-lite" in n and not re.search(r"preview|exp|tts|image|audio|live", n)]
    if not names:
        raise SystemExit("no flash-lite model available; set GEMINI_MODEL")
    def ver(n):
        m = re.search(r"gemini-(\d+(?:\.\d+)?)", n)
        return (float(m.group(1)) if m else 0, "latest" in n, n)
    return sorted(names, key=ver)[-1]


OPTIONAL_KEYS = [k for k, f in Classification.model_fields.items() if not f.is_required() or
                 "None" in str(f.annotation) or "Optional" in str(f.annotation)]

# Records Gemini could not answer validly are skipped by later runs (shared file, survives sessions).
def _default_skip_file() -> str:
    legacy = "/mnt/project-files/mri-pipeline/gemini_skip.json"  # the cloud routines' shared copy
    if os.path.exists(legacy):
        return legacy
    from .config import data_dir
    return str(data_dir() / "gemini_skip.json")


SKIP_FILE = os.environ.get("GEMINI_SKIP_FILE") or _default_skip_file()


def load_skip() -> dict:
    try:
        return json.load(open(SKIP_FILE))
    except Exception:
        return {}


def save_skip(skip: dict):
    try:
        with open(SKIP_FILE, "w") as f:
            json.dump(skip, f, indent=1)
    except Exception as e:
        print("  could not save skip list:", e)


SCHEMA_TEXT = json.dumps(Classification.model_json_schema()["properties"])


class Gemini:
    def __init__(self, model: str):
        self.model, self._last, self.requests = model, 0.0, 0

    def analyse(self, blocks: list[dict]) -> list[Classification]:
        prompt = ("Analyse these reports. Return ONLY a JSON array with exactly one object per report, same ids, "
                  f"with these keys and allowed values: {SCHEMA_TEXT}\n\nReports:\n{json.dumps(blocks)}")
        body = {"systemInstruction": {"parts": [{"text": SYSTEM}]},
                "contents": [{"role": "user", "parts": [{"text": prompt}]}],
                "generationConfig": {"responseMimeType": "application/json", "temperature": 0}}
        for attempt in range(6):
            wait = MIN_INTERVAL_S - (time.monotonic() - self._last)
            if wait > 0:
                time.sleep(wait)
            self._last = time.monotonic()
            try:
                r = requests.post(f"{API}/models/{self.model}:generateContent", headers=_headers(),
                                  json=body, timeout=240)
            except requests.exceptions.RequestException as e:
                print("  network error:", str(e)[:150])
                if attempt >= 2:
                    raise Unavailable(str(e)[:200])
                continue
            self.requests += 1
            if r.status_code != 200:
                print(f"  HTTP {r.status_code}: {r.text[:300]}")
            if r.status_code == 429:
                msg = r.text
                if "PerDay" in msg or "per_day" in msg.lower() or "daily" in msg.lower():
                    raise DailyQuota(msg[:300])
                time.sleep(min(60, 10 * (attempt + 1)))
                continue
            if r.status_code >= 500:
                if attempt >= 3:
                    raise Unavailable(r.text[:200])
                time.sleep(15 * (attempt + 1))
                continue
            r.raise_for_status()
            try:
                text = r.json()["candidates"][0]["content"]["parts"][0]["text"]
                data = json.loads(text)
                if isinstance(data, dict):
                    data = data.get("results") or next(v for v in data.values() if isinstance(v, list))
                out = []
                for x in data:
                    try:
                        if isinstance(x, dict):
                            for k in OPTIONAL_KEYS:
                                x.setdefault(k, None)
                            x.setdefault("summary", "")
                            x.setdefault("rationale", "")
                        out.append(Classification.model_validate(x))
                    except Exception as e:  # one bad record should not sink the batch
                        print("  invalid result skipped:", x.get("id"), str(e)[:120])
                return out
            except Exception as e:
                print("  unparsable answer:", str(e)[:200], r.text[:300])
                if attempt >= 2:
                    return []  # caller flags and skips the whole batch
                continue
        raise RuntimeError("Gemini kept failing")


def cmd_run(st, models: list[str], max_seconds: int, max_requests: int):
    t0, total = time.monotonic(), 0
    # strict linked-record check first (Thomas 2026-12-10): new candidate pairs at most every 3 h, <= 90 s
    from .linking import maybe_run_for_gemini
    maybe_run_for_gemini(st)
    for m in models:
        left = max_seconds - (time.monotonic() - t0)
        if left < 60:
            break
        g = Gemini(m)
        n, stop = _run_model(st, g, left, max_requests)
        total += n
        if stop:
            break
    print(f"Run total: {total} analysed in {int(time.monotonic() - t0)} s")


def _run_model(st, g: "Gemini", max_seconds: float, max_requests: int):
    """Returns (analysed, stop_all). stop_all is False when this model hit quota/overload."""
    t0, done, yes, skipped, stop = time.monotonic(), 0, 0, 0, True
    label = f"{g.model}, Gemini free tier"
    try:
        while time.monotonic() - t0 < max_seconds - 30 and g.requests < max_requests:
            skip = load_skip()
            excl = list(skip)
            notin = f" AND incident_id NOT IN ({','.join('?' * len(excl))})" if excl else ""
            rows = st.query(f"SELECT {','.join(FIELDS)} FROM incidents WHERE mri_incident=?{notin} "
                            "ORDER BY date_reported DESC LIMIT ?", (db.AWAITING, *excl, BATCH))
            if not rows:
                print("0 reports awaiting analysis")
                break
            byid = {r["incident_id"]: r for r in rows}
            results = [o for o in g.analyse([report_block(r) for r in rows]) if o.id in byid]
            stmts = []
            for o in results:
                sql, params = update_sql(build_update(byid[o.id], o, label))
                stmts.append((sql + " AND mri_incident='Awaiting LLM Analysis'", params))
            st.execute_many(stmts)
            done += len(stmts)
            yes += sum(o.is_mri_safety_incident for o in results)
            missing = set(byid) - {o.id for o in results}
            if missing:  # flag and skip, so the queue keeps moving (Claude picks them up later)
                skipped += len(missing)
                print("  no valid answer, skipped from now on:", sorted(missing))
                skip = load_skip()
                for i in missing:
                    skip[i] = f"{g.model} {time.strftime('%Y-%m-%d')}"
                save_skip(skip)
    except DailyQuota as e:
        print(f"Daily free-tier quota reached for {g.model}:", str(e)[:150])
        stop = False
    except Unavailable as e:
        print(f"{g.model} unavailable/overloaded:", str(e)[:150])
        stop = False
    print(f"Done: {done} analysed ({yes} Yes), {g.requests} requests, model {g.model}, "
          f"{int(time.monotonic() - t0)} s, {skipped} without answer")
    return done, stop


def cmd_compare(st, g: Gemini, n: int):
    rows = st.query(f"SELECT {','.join(FIELDS)}, mri_incident, category, device_class, incident_category, "
                    "event_timing, llm_model FROM incidents WHERE llm_model LIKE 'claude%' "
                    "ORDER BY random() LIMIT ?", (n,))
    agree = {f: 0 for f in COMPARE_FIELDS}
    total, diffs = 0, []
    for i in range(0, len(rows), BATCH):
        chunk = rows[i:i + BATCH]
        byid = {r["incident_id"]: r for r in chunk}
        for o in g.analyse([report_block(r) for r in chunk]):
            r = byid.get(o.id)
            if not r:
                continue
            total += 1
            claude = {"is_mri_safety_incident": r["mri_incident"] == "Yes", "category": r["category"],
                      "device_class": r["device_class"], "incident_category": r["incident_category"],
                      "patient_outcome": r["patient_outcome"], "event_timing": r["event_timing"]}
            gem = {f: getattr(o, f) for f in COMPARE_FIELDS}
            if gem["event_timing"] is None:
                gem["event_timing"] = db.NOT_STATED
            for f in COMPARE_FIELDS:
                if claude[f] == gem[f]:
                    agree[f] += 1
                else:
                    diffs.append((o.id, f, claude[f], gem[f]))
    print(json.dumps({"model": g.model, "compared": total,
                      "agreement_pct": {f: round(100 * agree[f] / max(total, 1)) for f in COMPARE_FIELDS}}, indent=1))
    for d in diffs[:40]:
        print("  diff", d)


def main(argv=None):
    p = argparse.ArgumentParser()
    p.add_argument("cmd", choices=["models", "run", "compare"])
    p.add_argument("--model")
    p.add_argument("--max-seconds", type=int, default=540)
    p.add_argument("--max-requests", type=int, default=10_000)
    p.add_argument("--n", type=int, default=30)
    p.add_argument("--local", help="SQLite file instead of Turso")
    a = p.parse_args(argv)
    if a.cmd == "models":
        print("\n".join(list_models()))
        return
    st = store.connect(a.local)
    models = a.model.split(",") if a.model else MODEL_CHAIN
    if a.cmd == "run":
        cmd_run(st, models, a.max_seconds, a.max_requests)
    else:
        cmd_compare(st, Gemini(models[0]), a.n)


if __name__ == "__main__":
    main()
