"""Normalise a raw MAUDE record and apply the cheap rule-based steps.

Rules do three jobs:
  1. MRI relevance pre-filter: does the narrative describe something that
     happened in or because of an MR exam, rather than "an MRI showed ..."?
  2. Decide whose manufacturer we keep: if the report was filed against the
     MRI scanner itself, the device we want is the *other* device in the
     story (implant, pump, ECG lead, ...), not the scanner.
  3. A transparent baseline for Implant / Non-implant and
     Malfunction / Heating / Discomfort / Others, used when no LLM is
     configured and as a cross-check on the LLM.
"""
from __future__ import annotations

from .countries import to_iso
from .manufacturers import normalize as normalize_manufacturer
import re

from .db import AWAITING, FILTERED, NOT_STATED

DATABASE_NAME = "FDA MAUDE (via openFDA device/event)"
MRI_SYSTEM_PRODUCT_CODES = {"LNH", "MOS", "LNI"}

_I = re.IGNORECASE
MR = r"(?:MRI|MRIS|MR|NMR|magnetic resonance)"

STRONG_EXPOSURE = [
    re.compile(rf"\b(?:during|while|after|following|post|prior to|before|undergo(?:ing|ne|es)?|underwent|having|had)\s+(?:an?\s+|the\s+|his\s+|her\s+|a\s+)?(?:\w+\s+){{0,2}}{MR}\b(?!\s+(?:showed|revealed|demonstrated|confirmed|indicated|was performed to))", _I),
    re.compile(rf"\b{MR}[- ]?(?:scan(?:ner)?s?|suite|room|machine|unit|environment|exam(?:ination)?s?|procedure|bore|magnet|table|technologist|tech|zone|session)\b", _I),
    re.compile(r"\b(?:1\.5|3(?:\.0)?|7)\s?-?\s?(?:T|tesla)\b", _I),
    re.compile(r"\b(?:projectile|missile effect|pulled (?:in)?to the (?:magnet|bore|scanner)|quench|static magnetic field|gradient field|RF (?:energy|heating|burn)|specific absorption rate|\bSAR\b)", _I),
]
# Mentions that show MR awareness but not an MR exposure ("unable to enter MRI mode",
# "MR conditional system"). Recorded, but on their own they do not make a candidate.
WEAK_MENTION = [
    re.compile(rf"\b{MR}[- ]?(?:mode|setting|safety|eligib\w+|conditional|unsafe|safe|compatible|labeling|labelling)\b", _I),
]
DIAGNOSTIC_ONLY = re.compile(rf"\b{MR}\s+(?:showed|shows|revealed|reveals|demonstrated|confirmed|indicated|of the|findings)\b", _I)

IMPLANT_WORDS = re.compile(
    r"\b(?:implant(?:ed|able)?|pacemaker|pacing|ICD|defibrillator|CRT-?[DP]|neurostimulator|stimulator|"
    r"DBS|deep brain|spinal cord stim|SCS|cochlear|stent|aneurysm clip|clip|shunt|valve|prosthe(?:sis|tic)|"
    r"lead(?:s)? (?:was|were|is)|infusion pump|intrathecal|port|loop recorder|ILR|insulin pump|CGM|glucose (?:sensor|monitor)|"
    r"breast (?:implant|expander)|tissue expander|bone screw|plate|rod|hip|knee|spinal fusion|IUD|"
    r"intrauterine|vagus nerve|VNS|bullet|shrapnel)\b", _I)
NON_IMPLANT_DEVICE_WORDS = re.compile(
    r"\b(?:ECG|EKG|electrode|pulse ox(?:imeter)?|SpO2|monitor(?:ing)? (?:cable|lead)|ventilator|anesthesia machine|"
    r"infusion pump|IV pole|syringe pump|oxygen (?:tank|cylinder|bottle)|wheelchair|stretcher|gurney|"
    r"defibrillator pad|catheter|thermometer|probe|coil|headphones?|ear ?plugs?|positioning pad|immobili[sz]er|"
    r"injector|contrast injector|power injector|halo|brace|hearing aid|external (?:processor|pump))\b", _I)
NON_MEDICAL_WORDS = re.compile(
    r"\b(?:cloth(?:es|ing)|shirt|bra|underwear|athletic wear|jewel(?:le)?ry|ring|earring|piercing|hair ?pin|"
    r"bobby pin|keys?|phone|cell ?phone|coins?|scissors|tools?|wrench|floor (?:buffer|polisher)|cleaning cart|"
    r"chair|mop bucket|fire extinguisher|ladder|magnet(?:ic)? (?:card|strip)|cosmetic|make-?up|mascara|"
    r"nicotine patch|medication patch|blanket|sheet|tattoo)\b", _I)

# For reports filed against the scanner: devices that are clearly *not* part of
# the MRI system (scanner parts such as coils, seals, tables are excluded on purpose).
OTHER_MEDICAL_DEVICE_IN_SCANNER_REPORT = re.compile(
    r"\b(?:implant(?:ed|able)?|pacemaker|ICD|defibrillator|neurostimulator|(?:spinal cord|deep brain|vagus nerve) stimulat\w*|"
    r"cochlear|stent|aneurysm clip|shunt|prosthe(?:sis|tic)|infusion pump|insulin pump|syringe pump|CGM|glucose (?:sensor|monitor)|"
    r"ECG|EKG|electrodes?|pulse ox(?:imeter)?|SpO2|ventilator|anesth?esia machine|oxygen (?:tank|cylinder|bottle)|"
    r"wheelchair|stretcher|gurney|IV pole|catheter|(?:contrast|power) injector|hearing aid|halo|tissue expander)\b", _I)

HEATING = re.compile(r"\b(?:burn(?:s|ed|t|ing)?|heat(?:ing|ed)?|hot|thermal|warm(?:th|ing)?|blister(?:s|ing)?|scorch|singed?|erythema|redness|temperature rise)\b", _I)
MALFUNCTION = re.compile(r"\b(?:malfunction(?:ed|ing)?|reset|power[- ]on reset|electrical reset|fail(?:ed|ure|s)?|damage[ds]?|error|fault|"
                         r"reprogram(?:med)?|inoperable|stopped (?:working|functioning)|did not (?:work|function)|"
                         r"loss of (?:capture|function|therapy)|inappropriate (?:shock|therapy|pacing)|artifact|displac(?:ed|ement)|"
                         r"dislodg(?:ed|ement)|migrat(?:ed|ion)|demagneti[sz]|battery depletion)\b", _I)
DISCOMFORT = re.compile(r"\b(?:pain(?:ful)?|discomfort|tingl(?:ing|e)|sensation|twitch(?:ing)?|stimulation|shock(?:ed)?|"
                        r"dizz(?:y|iness)|vertigo|nause(?:a|ous)|anxiety|claustrophob(?:ia|ic)|noise|hearing loss|tinnitus|"
                        r"uncomfortable|panic)\b", _I)


def _ymd(v: str | None) -> str | None:
    if v and len(v) == 8 and v.isdigit():
        return f"{v[:4]}-{v[4:6]}-{v[6:]}"
    return None


def narrative(rec: dict) -> str:
    parts = []
    for t in rec.get("mdr_text") or []:
        txt = (t.get("text") or "").strip()
        if txt:
            parts.append(f"[{t.get('text_type_code', 'Text')}] {txt}")
    return "\n".join(parts)


def mri_relevance(text: str, is_mri_system: bool) -> tuple[int, list[str]]:
    hits = []
    for pat in STRONG_EXPOSURE:
        m = pat.search(text)
        if m:
            hits.append(m.group(0)[:60])
    score = len(hits) + (3 if is_mri_system else 0)
    for pat in WEAK_MENTION:
        m = pat.search(text)
        if m:
            hits.append("weak:" + m.group(0)[:40])
    if not hits and DIAGNOSTIC_ONLY.search(text):
        score -= 1
    return score, hits


def rule_classify(text: str, implant_flag: str, involved_is_device: bool) -> tuple[str, str]:
    if not involved_is_device:
        implant = "not_applicable"
    elif implant_flag == "Y" or IMPLANT_WORDS.search(text):
        implant = "implant"
    else:
        implant = "non_implant"
    if HEATING.search(text):
        cat = "Heating"
    elif MALFUNCTION.search(text):
        cat = "Malfunction"
    elif DISCOMFORT.search(text):
        cat = "Discomfort"
    else:
        cat = "Others"
    return implant, cat


MAUDE_DETAIL_URL = "https://www.accessdata.fda.gov/scripts/cdrh/cfdocs/cfmaude/detail.cfm?mdrfoi__id={key}"
OPENFDA_URL = "https://api.fda.gov/device/event.json?search=mdr_report_key:{key}"


def _sourced(row: dict, col: str, val, pending: bool) -> None:
    if val not in (None, ""):
        row[col], row[f"{col}_source"] = val, "Original"
    elif pending:
        row[col], row[f"{col}_source"] = AWAITING, "Awaiting LLM"
    else:
        row[col], row[f"{col}_source"] = NOT_STATED, "n/a"


def normalise(rec: dict) -> dict:
    """Map one MAUDE record to an incidents row (lean schema v5). Keyword-filter
    candidates get "Awaiting LLM Analysis" in all LLM fields; other reports get
    mri_incident = "No (keyword filter)" and "Not Stated" elsewhere."""
    dev = (rec.get("device") or [{}])[0]
    key = rec.get("mdr_report_key")
    product_code = dev.get("device_report_product_code") or ""
    is_mri_system = product_code in MRI_SYSTEM_PRODUCT_CODES
    text = narrative(rec)
    score, _ = mri_relevance(text, is_mri_system)
    candidate = score >= 1
    brand, generic = (dev.get("brand_name") or "").strip(), (dev.get("generic_name") or "").strip()
    reported_device = " / ".join(x for x in (brand, generic) if x) or NOT_STATED
    row = {
        "incident_id": f"MAUDE-{key}",
        "database_name": DATABASE_NAME,
        "database_identifier": key,
        "record_type": "Incident Report",
        "report_link": MAUDE_DETAIL_URL.format(key=key),
        "date_reported": _ymd(rec.get("date_received")),
        "reported_event_type": rec.get("event_type") or NOT_STATED,
        "reported_device": reported_device,
        "reported_manufacturer": (dev.get("manufacturer_d_name") or "").strip() or NOT_STATED,
        "device_code": product_code or NOT_STATED,
        "mri_incident": AWAITING if candidate else FILTERED,
        "original_text": text or NOT_STATED,
    }
    _sourced(row, "incident_date", _ymd(rec.get("date_of_event")), candidate)
    _sourced(row, "country", to_iso((rec.get("reporter_country_code") or "").strip(), DATABASE_NAME), candidate)
    if is_mri_system:
        _sourced(row, "involved_device", None, candidate)
        _sourced(row, "involved_manufacturer", None, candidate)
    else:
        mfr = (dev.get("manufacturer_d_name") or rec.get("manufacturer_g1_name") or "").strip()
        _sourced(row, "involved_device", brand or generic, candidate)
        _sourced(row, "involved_manufacturer", normalize_manufacturer(mfr) if mfr else mfr, candidate)
    _sourced(row, "patient_outcome", "Fatal" if rec.get("event_type") == "Death" else None, candidate)
    for col in ("category", "device_class", "device_class_source", "area_of_use", "area_of_use_source", "incident_category", "event_timing", "field_strength_tesla",
                "body_region", "llm_summary", "llm_rationale", "llm_model", "llm_analysed_at"):
        row[col] = AWAITING if candidate else NOT_STATED
    return row
