"""Dashboard on your own machine: export the database to static JSON and serve the site.

  mri dashboard export            # DB (Turso or MRI_SQLITE) -> $MRI_DATA_DIR/www (site files + data/)
  mri dashboard serve [--port 8000] [--export]   # http://<host>:8000, also from other devices on the LAN

The site is the same plain HTML/JS as the GitHub Pages version (repo folders site/ and export/); nothing is
built and no database key ever reaches the browser.
"""
from __future__ import annotations

import argparse
import functools
import http.server
import os
import runpy
import shutil
import sys
from pathlib import Path

from .config import data_dir, load_env, repo_root


def www_dir() -> Path:
    return data_dir() / "www"


def export(out: Path | None = None) -> Path:
    load_env()
    root = repo_root()
    site, script = root / "site", root / "export" / "export.py"
    if not script.exists():
        raise SystemExit(f"export script not found at {script} (set MRI_REPO_ROOT to the repository folder)")
    www = out or www_dir()
    www.mkdir(parents=True, exist_ok=True)
    for f in site.iterdir():   # copy the site (data/ is regenerated below)
        if f.name == "data":
            continue
        dst = www / f.name
        if f.is_dir():
            shutil.copytree(f, dst, dirs_exist_ok=True)
        else:
            shutil.copy2(f, dst)
    argv = [str(script), str(www / "data")]
    if os.environ.get("MRI_SQLITE"):
        argv += ["--local", os.path.expanduser(os.environ["MRI_SQLITE"])]
    old = sys.argv
    sys.path.insert(0, str(script.parent))
    try:
        sys.argv = argv
        runpy.run_path(str(script), run_name="__main__")
    finally:
        sys.argv = old
        sys.path.remove(str(script.parent))
    return www


def serve(port: int, bind: str, do_export: bool):
    www = www_dir()
    if do_export or not (www / "data" / "incidents.json").exists():
        export(www)
    handler = functools.partial(http.server.SimpleHTTPRequestHandler, directory=str(www))
    with http.server.ThreadingHTTPServer((bind, port), handler) as httpd:
        print(f"Dashboard: http://localhost:{port}/  (serving {www}; Ctrl+C to stop)", flush=True)
        try:
            httpd.serve_forever()
        except KeyboardInterrupt:
            pass


def main(argv=None):
    p = argparse.ArgumentParser(prog="mri dashboard", description=__doc__,
                                formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("cmd", choices=["export", "serve"])
    p.add_argument("--port", type=int, default=int(os.environ.get("MRI_DASHBOARD_PORT", "8000")))
    p.add_argument("--bind", default=os.environ.get("MRI_DASHBOARD_BIND", "0.0.0.0"))
    p.add_argument("--export", action="store_true", help="serve: export fresh data first")
    a = p.parse_args(argv)
    if a.cmd == "export":
        print(f"exported to {export()}")
    else:
        serve(a.port, a.bind, a.export)


if __name__ == "__main__":
    main()
