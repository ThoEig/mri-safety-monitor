"""Settings for self-hosted runs (desktop, Raspberry Pi, Synology, Docker).

Everything comes from environment variables. A `.env` file (KEY=value lines) is read first if it exists:
$MRI_ENV_FILE, else ./.env, else ~/.config/mri-safety/.env. Values already set in the environment win.

Database choice (store.connect):
  MRI_SQLITE=/path/mri.sqlite         -> local SQLite file (created with the full schema if missing)
  TURSO_DATABASE_URL + TURSO_AUTH_TOKEN -> Turso (used when MRI_SQLITE is not set)
A module's own --local <file> argument wins over both.
"""
from __future__ import annotations

import os
from pathlib import Path

_loaded = False


def load_env() -> Path | None:
    """Read the first .env file found into os.environ (without overwriting). Returns its path."""
    global _loaded
    if _loaded:
        return None
    _loaded = True
    candidates = [os.environ.get("MRI_ENV_FILE"), ".env", str(Path.home() / ".config/mri-safety/.env")]
    for c in candidates:
        if not c:
            continue
        p = Path(c).expanduser()
        if not p.is_file():
            continue
        for line in p.read_text().splitlines():
            line = line.strip()
            if not line or line.startswith("#") or "=" not in line:
                continue
            k, v = line.split("=", 1)
            k = k.strip().removeprefix("export ").strip()
            v = v.strip()
            if len(v) >= 2 and v[0] == v[-1] and v[0] in "'\"":
                v = v[1:-1]
            if k and k not in os.environ:
                os.environ[k] = v
        return p
    return None


def data_dir() -> Path:
    """Working folder for logs, lock files, the Gemini skip list and the dashboard export."""
    load_env()
    d = Path(os.environ.get("MRI_DATA_DIR", "./data")).expanduser()
    d.mkdir(parents=True, exist_ok=True)
    return d


def repo_root() -> Path:
    """Folder that holds pipeline/, export/ and site/ (the git checkout or /app in Docker)."""
    return Path(os.environ.get("MRI_REPO_ROOT", Path(__file__).resolve().parents[2]))
