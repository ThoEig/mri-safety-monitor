"""mri: command line for the MRI safety incident pipeline (also `python -m mri_pipeline`).

Database extractions (one command per source; extra arguments go to the source module, see `mri extract X --help`)
  mri sources                          list sources
  mri extract fda [--start 2025-01-01] FDA MAUDE   (and: mhra swissmedic bfarm igj ansm hpra coded pmda pubmed
                                                    fda-recall ismrm)
  mri extract <source> --monthly       with the arguments the monthly job uses
  mri extract <source> --backfill-all  first full load of that source
  mri extract all                      every source with its monthly arguments

LLM analysis (each pathway on its own)
  mri llm status                       queue size per state
  mri llm gemini [run|models|compare]  Gemini free tier (GEMINI_API_KEY)
  mri llm claude [run|link|check]      Claude through the Claude Code CLI on your subscription
  mri llm queue  [next|apply|instructions]   manual hand-off (files in/out), any LLM or a person
  mri link [candidates|status|gemini|next|apply]   strict duplicate linking

Other
  mri health all|<source>...          gap + integrity checks (safety net), 2-year lookback
  mri db init | info | pull            local SQLite: create / show counts / copy all of Turso into it
  mri dashboard export | serve         dashboard on this machine
  mri run <job>                        monthly | gemini | claude | health | export (lock+log)
  mri scheduler                        run the jobs on their schedule (Docker / NAS)

Global option: --db FILE uses a local SQLite file instead of Turso (same as MRI_SQLITE=FILE).
"""
from __future__ import annotations

import os
import sys

from .config import load_env


def _usage(code=0):
    print(__doc__)
    sys.exit(code)


def main(argv=None):
    argv = list(sys.argv[1:] if argv is None else argv)
    load_env()
    if "--db" in argv:
        i = argv.index("--db")
        os.environ["MRI_SQLITE"] = argv[i + 1]
        del argv[i:i + 2]
    if not argv or argv[0] in ("-h", "--help", "help"):
        _usage()
    cmd, rest = argv[0], argv[1:]

    if cmd == "sources":
        from .sources import SOURCES
        for s in SOURCES:
            print(f"{s.name:11} {s.title}" + (f"  [{s.needs}]" if s.needs else ""))
    elif cmd == "extract":
        from .sources import BY_NAME, SOURCES
        if not rest:
            _usage(2)
        name, extra = rest[0], rest[1:]
        if name == "all":
            from .jobs import run_job
            sys.exit(run_job("monthly"))
        if name not in BY_NAME:
            sys.exit(f"unknown source '{name}'. Known: {', '.join(s.name for s in SOURCES)}")
        s = BY_NAME[name]
        if "--monthly" in extra:
            extra.remove("--monthly")
            extra = s.monthly_args() + extra
        if "--backfill-all" in extra:
            extra.remove("--backfill-all")
            extra = s.backfill_args + extra
        s.main(extra)
    elif cmd == "llm":
        if not rest:
            _usage(2)
        which, extra = rest[0], rest[1:]
        if which == "status":
            from .llm_queue import main as q
            q(["status"] + extra)
        elif which == "gemini":
            from .llm_gemini import main as g
            g(extra or ["run"])
        elif which == "claude":
            from .llm_claude import main as c
            c(extra or ["run"])
        elif which == "queue":
            from .llm_queue import main as q
            q(extra)
        else:
            _usage(2)
    elif cmd == "link":
        from .linking import main as lk
        lk(rest or ["status"])
    elif cmd == "health":
        from .health import main as h
        h(rest)
    elif cmd == "db":
        from .dbtools import main as d
        d(rest)
    elif cmd == "dashboard":
        from .dashboard import main as d
        d(rest or ["serve"])
    elif cmd == "run":
        from .jobs import run_job
        if not rest:
            _usage(2)
        sys.exit(run_job(rest[0]))
    elif cmd == "scheduler":
        from .jobs import scheduler
        scheduler()
    else:
        _usage(2)


if __name__ == "__main__":
    main()
