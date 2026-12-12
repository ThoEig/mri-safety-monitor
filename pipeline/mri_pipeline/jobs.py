"""Scheduled jobs for a self-hosted install: the same steps the cloud routines run today.

  mri run monthly     all extractions in order (one failing source does not stop the others), then the
                      FDA link verification inside the FDA step
  mri run gemini      Gemini free-tier backlog run (+ strict linking), needs GEMINI_API_KEY
  mri run claude      Claude Code CLI backlog run (+ strict linking), needs a signed-in Claude Code
  mri run health      mid-month health check of every source (health-fda | health-mhra: one source)
  mri run export      dashboard export
  mri scheduler       runs all of the above on their schedule (for Docker / Synology, where cron is awkward)

Every job takes a lock file (no two jobs write at once), logs to $MRI_DATA_DIR/logs/<job>-<date>.log and,
if MRI_NTFY_URL is set (e.g. https://ntfy.sh/<your-secret-topic>), sends a one-line summary.
"""
from __future__ import annotations

import contextlib
import io
import os
import sys
import time
import traceback
from datetime import datetime

from .config import data_dir, load_env

# cron-style default schedules (local time of the machine; override with env MRI_CRON_<JOB>, "off" disables)
DEFAULT_CRON = {
    "monthly": "23 4 3 * *",       # 3rd of the month 04:23 (as the cloud job)
    "health": "30 5 15 * *",        # mid-month health check of ALL sources (Thomas 2026-12-12)
    "health-fda": "off",            # single-source checks, still runnable by hand
    "health-mhra": "off",
    "gemini": "8 */4 * * *",        # every 4 h; skipped when GEMINI_API_KEY is not set
    "claude": "37 1 * * *",         # nightly; skipped unless MRI_CLAUDE_ENABLED=1
    "export": "17 6 * * *",         # dashboard data, after the nightly LLM runs
}


class _Tee(io.TextIOBase):
    def __init__(self, *streams):
        self.streams = streams

    def write(self, s):
        for st in self.streams:
            st.write(s)
            st.flush()
        return len(s)


def _stale(path) -> bool:
    """The lock's process is gone (POSIX), or the lock is older than 12 h (Windows, where os.kill(pid, 0) would
    send Ctrl+C)."""
    try:
        if os.name == "nt":
            return time.time() - path.stat().st_mtime > 12 * 3600
        os.kill(int(path.read_text().split()[0]), 0)
        return False
    except (ValueError, IndexError, ProcessLookupError, FileNotFoundError):
        return True
    except PermissionError:
        return False


@contextlib.contextmanager
def _lock(name: str, wait_s: int = 6 * 3600):
    """One writer at a time (all jobs share one lock). Stale locks (dead pid) are taken over."""
    path = data_dir() / "mri.lock"
    t0 = time.monotonic()
    while True:
        try:
            fd = os.open(path, os.O_CREAT | os.O_EXCL | os.O_WRONLY)
            os.write(fd, f"{os.getpid()} {name}".encode())
            os.close(fd)
            break
        except FileExistsError:
            if _stale(path):
                path.unlink(missing_ok=True)
                continue
            if time.monotonic() - t0 > wait_s:
                raise SystemExit(f"{name}: another job still holds {path}")
            time.sleep(30)
    try:
        yield
    finally:
        path.unlink(missing_ok=True)


def notify(text: str):
    url = os.environ.get("MRI_NTFY_URL")
    if not url:
        return
    try:
        import requests
        requests.post(url, data=text.encode()[:3000], timeout=20)
    except Exception as e:
        print("notification failed:", e)


def _call(label: str, fn, argv) -> bool:
    print(f"\n=== {label} {' '.join(argv)} ({datetime.now():%Y-%m-%d %H:%M}) ===", flush=True)
    try:
        fn(argv)
        return True
    except SystemExit as e:
        if e.code in (None, 0):
            return True
        print(f"{label} exited: {e.code}")
        return False
    except Exception:
        traceback.print_exc()
        return False


def _steps(job: str):
    from . import dashboard, health, linking, llm_claude, llm_gemini
    from .sources import SOURCES
    if job == "monthly":
        only = [s for s in os.environ.get("MRI_MONTHLY_SOURCES", "").split(",") if s]
        return [(f"extract {s.name}", s.main, s.monthly_args()) for s in SOURCES if not only or s.name in only]
    if job == "gemini":
        if not os.environ.get("GEMINI_API_KEY"):
            print("GEMINI_API_KEY not set: Gemini run skipped")
            return []
        return [("gemini", llm_gemini.main, ["run", "--max-seconds", os.environ.get("MRI_GEMINI_SECONDS", "3000")])]
    if job == "claude":
        return [("link candidates", linking.main, ["candidates"]),
                ("claude analysis", llm_claude.main, ["run"]),
                ("claude linking", llm_claude.main, ["link"])]
    if job == "health":
        return [("health all", health.main, ["all", "--max-letters", os.environ.get("MRI_HEALTH_LETTERS", "300")])]
    if job in ("health-fda", "health-mhra"):
        return [(job, health.main, [job.split("-")[1]])]
    if job == "export":
        return [("dashboard export", dashboard.main, ["export"])]
    raise SystemExit(f"unknown job {job}; one of {', '.join(DEFAULT_CRON)}")


def run_job(job: str) -> int:
    load_env()
    logs = data_dir() / "logs"
    logs.mkdir(exist_ok=True)
    log = open(logs / f"{job}-{datetime.now():%Y-%m-%d_%H%M}.log", "a")
    out, err = sys.stdout, sys.stderr
    sys.stdout = sys.stderr = _Tee(out, log)
    t0, results = time.monotonic(), []
    try:
        with _lock(job):
            for label, fn, argv in _steps(job):
                results.append((label, _call(label, fn, argv)))
    finally:
        sys.stdout, sys.stderr = out, err
    failed = [l for l, ok in results if not ok]
    summary = (f"MRI {job}: {len(results) - len(failed)}/{len(results)} steps ok in "
               f"{int(time.monotonic() - t0) // 60} min" + (f"; failed: {', '.join(failed)}" if failed else ""))
    print(summary, file=log)
    log.close()
    print(summary)
    if failed or job in ("monthly", "health", "health-fda", "health-mhra"):
        notify(summary)
    return 1 if failed else 0


# --- tiny cron ---------------------------------------------------------------------------------------------

def _field_match(expr: str, v: int) -> bool:
    for part in expr.split(","):
        step = 1
        if "/" in part:
            part, s = part.split("/")
            step = int(s)
        if part == "*":
            if v % step == 0:
                return True
            continue
        lo, hi = (part.split("-") + [part])[:2] if "-" in part else (part, part)
        if int(lo) <= v <= int(hi) and (v - int(lo)) % step == 0:
            return True
    return False


def cron_match(expr: str, t: datetime) -> bool:
    mi, h, dom, mon, dow = expr.split()
    return (_field_match(mi, t.minute) and _field_match(h, t.hour) and _field_match(dom, t.day)
            and _field_match(mon, t.month) and _field_match(dow, t.isoweekday() % 7))


def scheduler():
    """Foreground loop; checks every minute. Jobs run one after another (the lock serialises them anyway)."""
    load_env()
    crons = {j: os.environ.get(f"MRI_CRON_{j.upper().replace('-', '_')}", c) for j, c in DEFAULT_CRON.items()}
    if os.environ.get("MRI_CLAUDE_ENABLED") != "1":
        crons["claude"] = "off"
    crons = {j: c for j, c in crons.items() if c and c != "off"}
    print("scheduler:", crons, flush=True)
    last = None
    while True:
        now = datetime.now().replace(second=0, microsecond=0)
        if now != last:
            last = now
            for job, c in crons.items():
                if cron_match(c, now):
                    print(f"{now:%Y-%m-%d %H:%M} starting {job}", flush=True)
                    run_job(job)
        time.sleep(20)
