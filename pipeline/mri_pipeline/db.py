"""Lean schema (v5) for the MRI incident database. Plain SQL: works on SQLite/Turso and Postgres.

Source columns exist only for fields that can come from either the FDA record or the LLM.
All other FDA fields are always 'Original'; all analysis fields are always 'LLM'
(or "Not Stated" / "Awaiting LLM Analysis" when empty)."""
from __future__ import annotations

import sqlite3
from datetime import datetime, timezone

NOT_STATED = "Not Stated"
AWAITING = "Awaiting LLM Analysis"
FILTERED = "No (keyword filter)"
EMPTY = (None, "", NOT_STATED, AWAITING)

COLUMNS = [
    # report
    ("incident_id", "TEXT PRIMARY KEY"),      # <SOURCE>-<database_identifier>, e.g. MAUDE-841436
    ("database_name", "TEXT"),
    ("database_identifier", "TEXT"),          # FDA: MDR report key; MHRA: reference number
    ("record_type", "TEXT"),                  # Incident Report | Field Safety Notice | Recall
    ("report_link", "TEXT"),                  # web page of the record in the source database
    ("link_verified", "TEXT"),                # Verified | Failed
    ("link_checked_at", "TEXT"),
    # when and where
    ("incident_date", "TEXT"), ("incident_date_source", "TEXT"),
    ("date_reported", "TEXT"),                # when the source database received/published it
    ("country", "TEXT"), ("country_source", "TEXT"),
    # as filed with the source database
    ("reported_event_type", "TEXT"),          # as classified by the source (FDA: Death | Injury | Malfunction | Other)
    ("reported_device", "TEXT"),
    ("reported_manufacturer", "TEXT"),        # may be the MRI vendor
    ("device_code", "TEXT"),                  # source device code (FDA product code, GMDN, ...)
    # analysis
    ("mri_incident", "TEXT"),                 # Yes | No | Awaiting LLM Analysis | No (keyword filter)
    ("involved_device", "TEXT"), ("involved_device_source", "TEXT"),
    ("involved_manufacturer", "TEXT"), ("involved_manufacturer_source", "TEXT"),  # never the MRI vendor
    ("category", "TEXT"),           # Medical Device Incident | Non-Medical Device Incident (External Devices) | Scanner-Based Incident Only
    ("device_class", "TEXT"),       # Active Implant | Non-Active Implant | Active Non-Implanted | Non-Active Non-Implanted | N/A
    ("device_class_source", "TEXT"),  # LLM | LLM (public device info) | Rule (FDA product code) | Rule (implant system part); see device_class.py
    ("area_of_use", "TEXT"), ("area_of_use_source", "TEXT"),  # Neurological | Cardiovascular | Skeletal | Muscular | Other | N/A
    ("incident_category", "TEXT"),  # Heating | Mechanical (Force/Torque) | Malfunction | Others
    ("patient_outcome", "TEXT"), ("patient_outcome_source", "TEXT"),
        # No Harm | Minor Reversible Harm | Reversible Harm | Irreversible Harm | Fatal | Unknown
    ("event_timing", "TEXT"),       # Pre Scan | During Scan | Post Scan
    ("field_strength_tesla", "TEXT"),
    ("body_region", "TEXT"),
    # LLM
    ("llm_summary", "TEXT"),
    ("llm_rationale", "TEXT"),
    ("llm_model", "TEXT"),          # e.g. "claude-opus-5-5, Max plan, prompt v5"
    ("llm_analysed_at", "TEXT"),
    # original
    ("original_text", "TEXT"),
    # scientific publications only (record_type "Scientific Publication", literature.py); NULL for other sources
    ("study_type", "TEXT"),         # Case Report | Case Series | Clinical Study | Phantom / Lab / Simulation Study | Review / Guideline | Other (LLM)
    ("doi", "TEXT"),
    ("authors", "TEXT"),            # first 6 authors, "et al."
    ("journal", "TEXT"),
    ("text_basis", "TEXT"),         # Full text (PMC open access) | Abstract only: what the LLM read (full text never stored)
]
# columns that other modules add on the fly in Turso (linking.py); a new local SQLite file gets them at once
EXTRA_COLUMNS = ["linked_records", "linked_rationale"]
PUBLICATION_COLUMNS = ["study_type", "doi", "authors", "journal", "text_basis"]
COLUMN_NAMES = [c for c, _ in COLUMNS]
SOURCED = ["incident_date", "country", "involved_device", "involved_manufacturer", "patient_outcome"]
LLM_ONLY = ["category", "device_class", "device_class_source", "area_of_use", "area_of_use_source", "incident_category", "event_timing", "field_strength_tesla",
            "body_region", "llm_summary", "llm_rationale", "llm_model", "llm_analysed_at"]
# columns a re-extraction must not overwrite once the LLM has analysed a row
LLM_OWNED = set(LLM_ONLY) | {"mri_incident"} | set(SOURCED) | {f"{c}_source" for c in SOURCED}

SCHEMA = (
    "CREATE TABLE IF NOT EXISTS incidents (\n"
    + ",\n".join(f"    {c} {t}" for c, t in COLUMNS)
    + "\n);\n"
    "CREATE INDEX IF NOT EXISTS ix_inc_queue ON incidents(mri_incident);\n"
    "CREATE INDEX IF NOT EXISTS ix_inc_date ON incidents(incident_date);\n"
    "CREATE INDEX IF NOT EXISTS ix_inc_cat ON incidents(category, device_class, incident_category);\n"
    "CREATE TABLE IF NOT EXISTS pipeline_runs (run_id INTEGER PRIMARY KEY AUTOINCREMENT, started_at TEXT,"
    " finished_at TEXT, window_start TEXT, window_end TEXT, fetched INTEGER, mri_incidents INTEGER,"
    " llm_classified INTEGER, api_requests INTEGER);\n"
)
RAW_SCHEMA = ("CREATE TABLE IF NOT EXISTS raw_reports (mdr_report_key TEXT PRIMARY KEY, date_received TEXT,"
              " fetched_at TEXT NOT NULL, payload TEXT NOT NULL);\n")


def now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def connect(path: str) -> sqlite3.Connection:
    """Local working SQLite (raw JSON archive + incidents)."""
    con = sqlite3.connect(path)
    con.row_factory = sqlite3.Row
    con.executescript(RAW_SCHEMA + SCHEMA)
    return con


def save_raw(con, rec: dict) -> None:
    import json
    con.execute("INSERT OR REPLACE INTO raw_reports VALUES (?,?,?,?)",
                (rec.get("mdr_report_key"), rec.get("date_received"), now(), json.dumps(rec)))


def insert_sql(row: dict) -> tuple[str, tuple]:
    """INSERT-ONLY (Thomas, 2026-12-09): extractions never overwrite data already pulled.
    A row whose incident_id already exists is skipped entirely: its original text, source fields
    and LLM results stay exactly as they are."""
    cols = list(row)
    return (f"INSERT INTO incidents ({','.join(cols)}) VALUES ({','.join('?' * len(cols))}) "
            f"ON CONFLICT(incident_id) DO NOTHING", tuple(row.values()))


# Kept under the old name so every loader (FDA, MHRA, Swissmedic, BfArM, IGJ, health) is insert-only.
upsert_sql = insert_sql


def strip_llm_owned(row: dict) -> dict:
    return {k: v for k, v in row.items() if k not in LLM_OWNED}


def upsert_incident(con, row: dict) -> None:
    ex = con.execute("SELECT mri_incident FROM incidents WHERE incident_id=?", (row["incident_id"],)).fetchone()
    if ex and ex[0] in ("Yes", "No"):
        row = strip_llm_owned(row)
    con.execute(*upsert_sql(row))
