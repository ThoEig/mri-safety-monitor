"""LLM analysis with Claude through the Claude Code CLI in headless mode (`claude -p`), signed in with a
Claude subscription (Pro/Max). No API key and no per-token bill: the run counts against the plan's usage limits,
exactly like the nightly Claude runs in the cloud. Same prompt (llm.SYSTEM), same output fields and the same
writer (classify.build_update) as llm_gemini.py.

Setup (once per machine, see README "Claude pathway"):
  install Claude Code:   curl -fsSL https://claude.ai/install.sh | bash     (x86_64 and ARM64 / Raspberry Pi)
  sign in:               claude            (interactive, once)   or, on a machine without a browser:
                         run `claude setup-token` on your desktop, put the token in .env as
                         CLAUDE_CODE_OAUTH_TOKEN=...   (valid about one year)

Usage:
  python -m mri_pipeline.llm_claude run --max-reports 1000 --max-seconds 3600   # oldest awaiting first
  python -m mri_pipeline.llm_claude run --model sonnet --batch 20
  python -m mri_pipeline.llm_claude link --max-pairs 200                         # strict duplicate verdicts
  python -m mri_pipeline.llm_claude check                                        # one tiny call: is the CLI signed in?

Works oldest-first (Gemini works newest-first) and only writes rows still "Awaiting LLM Analysis", so both
pathways can run at the same time without overwriting each other. Stops at the first usage-limit message;
records not answered stay in the queue for the next run.

Env: MRI_CLAUDE_MODEL (default haiku), MRI_CLAUDE_BATCH (default 20), MRI_CLAUDE_BIN (default claude),
     MRI_CLAUDE_MAX_REPORTS (default 1000 per run: keep it well below your plan's limits if you use Claude yourself).
"""
from __future__ import annotations

import argparse
import json
import os
import re
import shutil
import subprocess
import time

from . import db, store
from .classify import build_update, update_sql
from .config import load_env
from .llm import SYSTEM, Classification, report_block
from .llm_queue import FIELDS

load_env()
SCHEMA_TEXT = json.dumps(Classification.model_json_schema()["properties"])
OPTIONAL_KEYS = [k for k, f in Classification.model_fields.items() if not f.is_required() or
                 "None" in str(f.annotation) or "Optional" in str(f.annotation)]
LIMIT_WORDS = re.compile(r"usage limit|rate limit|limit reached|limit will reset|resets? at|429|overloaded|"
                         r"credit balance|out of extra usage", re.I)


class UsageLimit(Exception):
    pass


class NotSignedIn(Exception):
    pass


def _bin() -> str:
    b = os.environ.get("MRI_CLAUDE_BIN", "claude")
    if not shutil.which(b):
        raise SystemExit(f"Claude Code CLI '{b}' not found. Install it: curl -fsSL https://claude.ai/install.sh | bash")
    return b


def ask(system: str, prompt: str, model: str, timeout: int = 900) -> str:
    """One headless Claude Code call with no tools. Returns the answer text."""
    cmd = [_bin(), "-p", "--model", model, "--output-format", "json", "--tools", "",
           "--no-session-persistence", "--system-prompt", system]
    p = subprocess.run(cmd, input=prompt, capture_output=True, text=True, timeout=timeout)
    raw = (p.stdout or "").strip()
    try:
        out = json.loads(raw.splitlines()[-1]) if raw else {}
    except json.JSONDecodeError:
        out = {"is_error": True, "result": raw}
    text = out.get("result") or ""
    if p.returncode != 0 or out.get("is_error"):
        msg = f"{text} {p.stderr or ''}".strip()[:400]
        if LIMIT_WORDS.search(msg) or out.get("api_error_status") == 429:
            raise UsageLimit(msg)
        if re.search(r"not signed in|authentication|log ?in|invalid api key|oauth", msg, re.I):
            raise NotSignedIn(msg + "  -> run `claude` once to sign in, or set CLAUDE_CODE_OAUTH_TOKEN "
                                    "(from `claude setup-token`) in .env")
        raise RuntimeError(f"claude exited {p.returncode}: {msg}")
    return text


def _json_list(text: str) -> list:
    t = text.strip()
    t = re.sub(r"^```(?:json)?\s*|\s*```$", "", t)
    if not t.startswith(("[", "{")):
        m = re.search(r"[\[{].*[\]}]", t, re.S)
        t = m.group(0) if m else t
    data = json.loads(t)
    if isinstance(data, dict):
        data = data.get("results") or next(v for v in data.values() if isinstance(v, list))
    return data


def analyse(blocks: list[dict], model: str) -> list[Classification]:
    prompt = ("Analyse these reports. Return ONLY a JSON array (no prose, no code fence) with exactly one object "
              f"per report, same ids, with these keys and allowed values: {SCHEMA_TEXT}\n\n"
              f"Reports:\n{json.dumps(blocks, ensure_ascii=False)}")
    for attempt in range(2):
        text = ask(SYSTEM, prompt, model)
        try:
            data = _json_list(text)
        except Exception as e:
            print("  unparsable answer:", str(e)[:150], text[:200])
            continue
        out = []
        for x in data:
            try:
                if isinstance(x, dict):
                    for k in OPTIONAL_KEYS:
                        x.setdefault(k, None)
                    x.setdefault("summary", "")
                    x.setdefault("rationale", "")
                out.append(Classification.model_validate(x))
            except Exception as e:
                print("  invalid result skipped:", (x or {}).get("id") if isinstance(x, dict) else x, str(e)[:120])
        return out
    return []


def cmd_run(st, model: str, batch: int, max_reports: int, max_seconds: int) -> int:
    t0, done, yes, tried, fails = time.monotonic(), 0, 0, set(), 0
    label = f"claude {model}, Claude Code CLI on subscription"
    while done < max_reports and time.monotonic() - t0 < max_seconds:
        excl = list(tried)
        notin = f" AND incident_id NOT IN ({','.join('?' * len(excl))})" if excl else ""
        n = min(batch, max_reports - done)
        rows = st.query(f"SELECT {','.join(FIELDS)} FROM incidents WHERE mri_incident=?{notin} "
                        "ORDER BY date_reported LIMIT ?", (db.AWAITING, *excl, n))
        if not rows:
            print("0 reports awaiting analysis")
            break
        byid = {r["incident_id"]: r for r in rows}
        tried |= set(byid)   # never ask twice in one run (unanswered rows wait for the next run)
        try:
            results = [o for o in analyse([report_block(r) for r in rows], model) if o.id in byid]
        except UsageLimit as e:
            print("Claude usage limit reached, stopping:", str(e)[:200])
            break
        except NotSignedIn as e:
            print("Claude Code is not signed in, stopping:", str(e)[:300])
            break
        except (RuntimeError, subprocess.TimeoutExpired) as e:
            fails += 1
            print("  batch failed:", str(e)[:200])
            if fails >= 3:
                print("3 failed batches in a row, stopping")
                break
            continue
        fails = 0
        stmts = []
        for o in results:
            sql, params = update_sql(build_update(byid[o.id], o, label))
            stmts.append((sql + " AND mri_incident='Awaiting LLM Analysis'", params))
        st.execute_many(stmts)
        done += len(stmts)
        yes += sum(o.is_mri_safety_incident for o in results)
        print(f"  {done} analysed ({yes} Yes), {int(time.monotonic() - t0)} s")
    print(f"Claude run: {done} analysed ({yes} Yes) with {model} in {int(time.monotonic() - t0)} s")
    return done


def cmd_link(st, model: str, max_pairs: int, max_seconds: int) -> dict:
    """Strict duplicate verdicts for link_candidates (same as linking.cmd_gemini, answered by Claude)."""
    from .linking import LINK_SYSTEM, apply_verdicts, ensure_schema, load_pairs
    ensure_schema(st)
    t0, total = time.monotonic(), {"checked": 0, "same": 0}
    while total["checked"] < max_pairs and time.monotonic() - t0 < max_seconds:
        cands, recs = load_pairs(st, min(20, max_pairs - total["checked"]))
        if not cands:
            break
        from .linking import pair_block
        prompt = ("Return ONLY a JSON array, one verdict object per pair, as described.\n\nPairs:\n"
                  + json.dumps([pair_block(c, recs) for c in cands], ensure_ascii=False))
        try:
            data = _json_list(ask(LINK_SYSTEM, prompt, model))
        except (UsageLimit, NotSignedIn) as e:
            print("Claude stopped:", str(e)[:200])
            break
        except Exception as e:
            print("  link batch failed:", str(e)[:200])
            break
        res = apply_verdicts(st, data, f"claude {model}, Claude Code CLI on subscription, link prompt v1")
        total = {k: total[k] + res[k] for k in total}
        if not res["checked"]:
            break
    print(f"linking (Claude): {total}")
    return total


def main(argv=None):
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("cmd", choices=["run", "link", "check"])
    p.add_argument("--model", default=os.environ.get("MRI_CLAUDE_MODEL", "haiku"),
                   help="Claude Code model alias or id (haiku, sonnet, opus, ...)")
    p.add_argument("--batch", type=int, default=int(os.environ.get("MRI_CLAUDE_BATCH", "20")))
    p.add_argument("--max-reports", type=int, default=int(os.environ.get("MRI_CLAUDE_MAX_REPORTS", "1000")))
    p.add_argument("--max-pairs", type=int, default=200)
    p.add_argument("--max-seconds", type=int, default=3 * 3600)
    p.add_argument("--local", help="SQLite file instead of Turso")
    a = p.parse_args(argv)
    if a.cmd == "check":
        try:
            print("Claude Code answers:", ask("Answer with one word.", "Say OK.", a.model, timeout=120))
        except (UsageLimit, NotSignedIn, RuntimeError) as e:
            raise SystemExit(f"Claude Code check failed: {e}")
        return
    st = store.connect(a.local)
    if a.cmd == "run":
        cmd_run(st, a.model, a.batch, a.max_reports, a.max_seconds)
    else:
        cmd_link(st, a.model, a.max_pairs, a.max_seconds)


if __name__ == "__main__":
    main()
