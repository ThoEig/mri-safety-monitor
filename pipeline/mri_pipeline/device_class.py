"""Device class (Thomas 2026-12-10): active vs non-active (EU MDR Art. 2(4)) x implant vs non-implant.

Classes: Active Implant | Non-Active Implant | Active Non-Implanted | Non-Active Non-Implanted | N/A (no device
besides the scanner). device_class_source says where the value came from:
  LLM                          the LLM, from the report
  LLM (public device info)     the LLM, using public product information (FDA product code, GUDID, 510(k)/PMA,
                               manufacturer documentation) because the report alone did not say
  Rule (FDA product code)      deterministic fix from the FDA product code table (product_codes.json)
  Rule (implant system part)   deterministic fix: lead/catheter of an active implant system = Active Implant
  Awaiting LLM Analysis / n/a

Area of use (Thomas 2026-12-10), one layer below the class: Neurological | Cardiovascular | Hearing | Skeletal |
Muscular | External / Body Worn | Other | N/A (no medical device involved). Hearing and External / Body Worn added
2026-12-11 (prompt v11, tools/area_refine_2026-12-11.py). area_of_use_source: LLM | LLM (public device info) |
Rule (FDA product code) | Rule (device name) | Rule (report summary) (hearing implant named in the LLM summary of a
generically named device) | LLM (from summary) (area-only pass over involved device + summary).
"""
from __future__ import annotations

import json
import os

AREAS = ["Neurological", "Cardiovascular", "Hearing", "Skeletal", "Muscular", "External / Body Worn", "Other"]
SRC_RULE_NAME = "Rule (device name)"
SRC_RULE_SUMMARY = "Rule (report summary)"
SRC_LLM_SUMMARY = "LLM (from summary)"
CLASSES = ["Active Implant", "Non-Active Implant", "Active Non-Implanted", "Non-Active Non-Implanted"]
SRC_LLM = "LLM"
SRC_LLM_PUBLIC = "LLM (public device info)"
SRC_RULE_CODE = "Rule (FDA product code)"
SRC_RULE_SYSTEM = "Rule (implant system part)"

_TABLE = None


def table() -> dict:
    global _TABLE
    if _TABLE is None:
        with open(os.path.join(os.path.dirname(__file__), "product_codes.json"), encoding="utf-8") as f:
            _TABLE = json.load(f)["codes"]
    return _TABLE


def fda_hint(database_name: str | None, code: str | None) -> dict | None:
    """Public FDA classification of the product code the report was filed under (FDA rows only)."""
    if not (database_name or "").startswith("FDA") or not code:
        return None
    e = table().get(code)
    if not e:
        return None
    return {"fda_product_code_name": e["fda_device_name"], "fda_implant_flag": e["fda_implant_flag"],
            "typical_device_class": e["device_class"], "typical_area_of_use": e.get("area_of_use")}
