"""Local database helpers.

  mri --db data/mri.sqlite db init      create an empty local database with the full schema
  mri --db data/mri.sqlite db info      rows per source and per LLM state
  mri --db data/mri.sqlite db pull      copy every table from Turso (TURSO_* in .env) into the local file
                                        (insert or replace; safe to repeat; ~10-20 min for the full DB)

With `pull` you can leave Turso: copy once, then set MRI_SQLITE in .env and remove the TURSO_* lines.
"""
from __future__ import annotations

import argparse
import json
import os
import re

from . import store


def _local():
    path = os.environ.get("MRI_SQLITE")
    if not path:
        raise SystemExit("Give the local file: mri --db data/mri.sqlite db ...  (or MRI_SQLITE in .env)")
    return store.SQLiteStore(os.path.expanduser(path))


def info(st):
    print(json.dumps({
        "by_source": {r["database_name"]: r["n"] for r in st.query(
            "SELECT database_name, count(*) n FROM incidents GROUP BY 1 ORDER BY 2 DESC")},
        "by_llm_state": {r["mri_incident"]: r["n"] for r in st.query(
            "SELECT mri_incident, count(*) n FROM incidents GROUP BY 1 ORDER BY 2 DESC")},
    }, indent=1, ensure_ascii=False))


def pull(page: int = 1000):
    from .config import load_env
    load_env()
    url, token = os.environ.get("TURSO_DATABASE_URL"), os.environ.get("TURSO_AUTH_TOKEN")
    if not (url and token):
        raise SystemExit("pull needs TURSO_DATABASE_URL and TURSO_AUTH_TOKEN")
    remote, local = store.TursoStore(url, token), _local()
    tables = remote.query("SELECT name, sql FROM sqlite_master WHERE type='table' "
                          "AND name NOT LIKE 'sqlite_%' AND name NOT LIKE '_litestream%'")
    for t in tables:
        name = t["name"]
        ddl = re.sub(r"^CREATE TABLE\s+(IF NOT EXISTS\s+)?", "CREATE TABLE IF NOT EXISTS ", t["sql"], flags=re.I)
        local.con.execute(ddl)
        have = {r[1] for r in local.con.execute(f'PRAGMA table_info("{name}")')}
        cols = [r["name"] for r in remote.query(f'PRAGMA table_info("{name}")')]
        for c in cols:
            if c not in have:
                local.con.execute(f'ALTER TABLE "{name}" ADD COLUMN "{c}"')
        collist = ",".join(f'"{c}"' for c in cols)
        last, n = -1, 0
        while True:
            rows = remote.query(f'SELECT rowid AS _rid, {collist} FROM "{name}" WHERE rowid > ? '
                                f'ORDER BY rowid LIMIT ?', (last, page))
            if not rows:
                break
            last = rows[-1]["_rid"]
            local.con.executemany(f'INSERT OR REPLACE INTO "{name}" ({collist}) VALUES ({",".join("?" * len(cols))})',
                                  [tuple(r[c] for c in cols) for r in rows])
            local.con.commit()
            n += len(rows)
            if n % 10000 < page:
                print(f"  {name}: {n} rows", flush=True)
        print(f"{name}: {n} rows copied", flush=True)
    info(local)


def main(argv=None):
    p = argparse.ArgumentParser(prog="mri db", description=__doc__,
                                formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("cmd", choices=["init", "info", "pull"])
    a = p.parse_args(argv)
    if a.cmd == "init":
        st = _local()
        print(f"local database ready: {st.path}")
    elif a.cmd == "info":
        info(store.connect(None))
    else:
        pull()


if __name__ == "__main__":
    main()
