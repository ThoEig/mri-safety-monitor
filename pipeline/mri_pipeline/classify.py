"""Turn one LLM answer into the column updates for the lean schema (v5)."""
from __future__ import annotations

from . import db
from .area_rules import area_from_name, body_worn, hearing
from .device_class import SRC_LLM, SRC_LLM_PUBLIC, SRC_RULE_CODE, SRC_RULE_NAME, table
from .llm import PROMPT_VERSION, Classification
from .manufacturers import normalize as normalize_manufacturer


def build_update(row: dict, out: Classification, model_label: str) -> dict:
    """Values from the FDA record stay (source 'Original'); the LLM fills what is
    missing (source 'LLM'); what nobody can tell becomes "Not Stated" (source 'n/a').
    Analysis fields always come from the LLM."""
    upd: dict = {"incident_id": row["incident_id"]}

    def llm_only(col, val):
        upd[col] = db.NOT_STATED if val in (None, "") else (str(val) if col == "field_strength_tesla" else val)

    def sourced(col, val, prefer_llm=False):
        orig = row.get(col)
        has_orig = row.get(f"{col}_source") == "Original" and orig not in db.EMPTY
        if has_orig and not prefer_llm:
            upd[col], upd[f"{col}_source"] = orig, "Original"
        elif val not in (None, "", "Unknown") or (col == "patient_outcome" and val == "Unknown"):
            upd[col], upd[f"{col}_source"] = val, "LLM"
        elif has_orig:
            upd[col], upd[f"{col}_source"] = orig, "Original"
        else:
            upd[col], upd[f"{col}_source"] = db.NOT_STATED, "n/a"

    upd["mri_incident"] = "Yes" if out.is_mri_safety_incident else "No"
    llm_only("category", out.category)
    llm_only("device_class", out.device_class)
    upd["device_class_source"] = (SRC_LLM_PUBLIC if out.device_class_basis == "Public device information"
                                  else SRC_LLM)
    if out.device_class == "N/A" or out.category != "Medical Device Incident":
        upd["area_of_use"], upd["area_of_use_source"] = "N/A", SRC_LLM
    elif out.area_of_use and out.area_of_use != "N/A":
        upd["area_of_use"], upd["area_of_use_source"] = out.area_of_use, upd["device_class_source"]
    else:
        upd["area_of_use"], upd["area_of_use_source"] = db.NOT_STATED, "n/a"
    llm_only("incident_category", out.incident_category)
    llm_only("event_timing", out.event_timing)
    llm_only("field_strength_tesla", out.field_strength_tesla)
    llm_only("body_region", out.body_region)
    sourced("incident_date", out.event_date)
    if upd["incident_date_source"] == "LLM" and out.event_date_basis == "Other date in text":
        upd["incident_date_source"] = "LLM (other date in text)"
    elif upd["incident_date_source"] == "n/a" and row.get("date_reported") not in db.EMPTY:
        upd["incident_date"], upd["incident_date_source"] = row["date_reported"], "Report date"
    sourced("country", (out.event_country or "").strip().upper() or None)
    sourced("patient_outcome", out.patient_outcome)
    if out.category == "Scanner-Based Incident Only":
        for c in ("involved_device", "involved_manufacturer"):
            upd[c], upd[f"{c}_source"] = "N/A", "LLM"
    else:
        # for reports filed against the scanner the LLM names the real device
        scanner = (row.get("database_name") or "").startswith("FDA MAUDE") and row.get("device_code") in ("LNH", "MOS", "LNI")
        sourced("involved_device", out.involved_device, prefer_llm=scanner)
        sourced("involved_manufacturer", out.involved_manufacturer, prefer_llm=scanner)
        upd["involved_manufacturer"] = normalize_manufacturer(upd["involved_manufacturer"])
    area_rules_after_llm(row, upd)
    if row.get("record_type") == "Scientific Publication":
        upd["study_type"] = out.study_type or db.NOT_STATED
    upd["llm_summary"] = out.summary
    upd["llm_rationale"] = out.rationale
    upd["llm_model"] = f"{model_label}, prompt {PROMPT_VERSION}"
    upd["llm_analysed_at"] = db.now()
    return upd


def area_rules_after_llm(row: dict, upd: dict) -> None:
    """Deterministic area checks (Thomas 2026-12-11): a hearing implant system part is always "Hearing", a named
    body-worn device (insulin pump, CGM, hearing aid ...) of a non-implanted class is "External / Body Worn", and an
    area the LLM left empty is filled from the device name or the FDA product code when they are clear."""
    if upd.get("area_of_use") == "N/A":
        return
    dev, cls = upd.get("involved_device"), upd.get("device_class")
    if hearing(dev) and upd["area_of_use"] != "Hearing":
        upd["area_of_use"], upd["area_of_use_source"] = "Hearing", SRC_RULE_NAME
    elif body_worn(dev, cls) and upd["area_of_use"] != "External / Body Worn":
        upd["area_of_use"], upd["area_of_use_source"] = "External / Body Worn", SRC_RULE_NAME
    elif upd["area_of_use"] == db.NOT_STATED:
        a = area_from_name(dev, cls)
        if a:
            upd["area_of_use"], upd["area_of_use_source"] = a, SRC_RULE_NAME
        elif (row.get("database_name") or "").startswith("FDA") and upd.get("involved_device_source") == "Original":
            a = (table().get(row.get("device_code")) or {}).get("area_of_use")
            if a and not (a == "External / Body Worn" and cls not in ("Active Non-Implanted", "Non-Active Non-Implanted")):
                upd["area_of_use"], upd["area_of_use_source"] = a, SRC_RULE_CODE


def update_sql(upd: dict) -> tuple[str, tuple]:
    cols = [c for c in upd if c != "incident_id"]
    return (f"UPDATE incidents SET {','.join(c + '=?' for c in cols)} WHERE incident_id=?",
            tuple(upd[c] for c in cols) + (upd["incident_id"],))
