"""Database access: Turso (via its HTTP API, which works behind proxies) when
TURSO_DATABASE_URL/TURSO_AUTH_TOKEN are set, otherwise a local SQLite file.
Rows come back as dicts."""
from __future__ import annotations

import base64
import os
import sqlite3
import time

import requests


def _arg(v):
    if v is None:
        return {"type": "null"}
    if isinstance(v, bool):
        return {"type": "integer", "value": str(int(v))}
    if isinstance(v, int):
        return {"type": "integer", "value": str(v)}
    if isinstance(v, float):
        return {"type": "float", "value": v}
    if isinstance(v, (bytes, bytearray)):
        return {"type": "blob", "base64": base64.b64encode(v).decode()}
    return {"type": "text", "value": str(v)}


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


class TursoStore:
    def __init__(self, url: str, token: str):
        self.url = url.replace("libsql://", "https://").rstrip("/") + "/v2/pipeline"
        self.s = requests.Session()
        self.s.headers["Authorization"] = f"Bearer {token}"

    def run(self, stmts: list[tuple[str, tuple]]) -> list[list[dict]]:
        reqs = [{"type": "execute", "stmt": {"sql": q, "args": [_arg(a) for a in p]}} for q, p in stmts]
        reqs.append({"type": "close"})
        for attempt in range(6):
            try:
                r = self.s.post(self.url, json={"requests": reqs}, timeout=300)
                if r.status_code == 429 or r.status_code >= 500:
                    raise IOError(f"HTTP {r.status_code}")
                r.raise_for_status()
                break
            except (IOError, requests.RequestException):
                if attempt == 5:
                    raise
                time.sleep(5 * (attempt + 1))
        out = []
        for res in r.json()["results"][:-1]:
            if res["type"] != "ok":
                raise RuntimeError(res.get("error"))
            result = res["response"]["result"]
            cols = [c["name"] for c in result["cols"]]
            out.append([dict(zip(cols, (_val(c) for c in row))) for row in result["rows"]])
        return out

    def query(self, sql: str, params: tuple = ()) -> list[dict]:
        return self.run([(sql, tuple(params))])[0]

    def execute_many(self, stmts: list[tuple[str, tuple]]) -> None:
        for i in range(0, len(stmts), 200):
            self.run(stmts[i:i + 200])


class SQLiteStore:
    def __init__(self, path: str):
        from . import db
        os.makedirs(os.path.dirname(os.path.abspath(path)), exist_ok=True)
        self.path = path
        self.con = sqlite3.connect(path, timeout=60)
        self.con.row_factory = sqlite3.Row
        self.con.execute("PRAGMA journal_mode=WAL")
        # a new file gets the full schema; an older file gets any column added since (all TEXT, all optional)
        self.con.executescript(db.SCHEMA)
        have = {r[1] for r in self.con.execute("PRAGMA table_info(incidents)")}
        for c, t in db.COLUMNS + [(c, "TEXT") for c in db.EXTRA_COLUMNS]:
            if c not in have:
                self.con.execute(f"ALTER TABLE incidents ADD COLUMN {c} {t.replace('PRIMARY KEY', '').strip()}")
        self.con.commit()

    def run(self, stmts: list[tuple[str, tuple]]) -> list[list[dict]]:
        """Same call shape as TursoStore.run: one result list per statement."""
        out = [[dict(r) for r in self.con.execute(q, p).fetchall()] for q, p in stmts]
        self.con.commit()
        return out

    def query(self, sql: str, params: tuple = ()) -> list[dict]:
        rows = [dict(r) for r in self.con.execute(sql, params).fetchall()]
        self.con.commit()
        return rows

    def execute_many(self, stmts: list[tuple[str, tuple]]) -> None:
        for q, p in stmts:
            self.con.execute(q, p)
        self.con.commit()


def connect(local_path: str | None = None):
    """--local <file> > MRI_SQLITE > Turso (TURSO_DATABASE_URL + TURSO_AUTH_TOKEN). See config.py."""
    from .config import load_env
    load_env()
    local_path = local_path or os.environ.get("MRI_SQLITE")
    if local_path:
        return SQLiteStore(os.path.expanduser(local_path))
    url, token = os.environ.get("TURSO_DATABASE_URL"), os.environ.get("TURSO_AUTH_TOKEN")
    if url and token:
        return TursoStore(url, token)
    raise SystemExit("No database: set MRI_SQLITE=<file> for a local SQLite file, or TURSO_DATABASE_URL and "
                     "TURSO_AUTH_TOKEN for Turso (in the environment or in .env), or pass --local <file>.")
