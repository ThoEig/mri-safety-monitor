"""LLM instructions and output schema. The daily job (llm_queue.py) has Claude
analyse awaiting reports on the Max plan; no paid API is called."""
from __future__ import annotations

from typing import Literal, Optional

from pydantic import BaseModel

from .device_class import fda_hint

PROMPT_VERSION = "v11"

SYSTEM = """You review records from medical device safety databases (FDA MAUDE incident reports, MHRA field
safety notices, and others; see each record's "database" and "record_type") for an MRI safety database.
For a field safety notice or recall, "the event" means the safety issue the notice describes.
You get several reports, each with an id. Return one result per report, same ids.
Fill every field you can from the narrative AND the structured report fields given (e.g. the date of
event, country, device names). Use null only when neither states it; never invent values.

1. is_mri_safety_incident: true only if an event happened in the MR environment or was caused by an MR exam
   (static field, gradients, RF, acoustic noise, the scanner, the MR room), or a device failed or was damaged
   because of MRI. False if MRI is only a diagnostic finding ("an MRI showed a fracture"), only planned, only
   pasted labelling text, or a device's "MRI mode" could not be enabled without any MR exposure.
   Borderline rules:
   a. Image quality or software issues (artefacts, wrong protocol, software crash, patient or image
      mix-up, lost data) are false, unless a patient was harmed or put at real risk (e.g. an implant
      scanned in the wrong mode or at too high SAR/RF power, or exposure outside an implant's conditions).
   b. An implant or device failing after an MRI is true only if the report names or suspects the MRI as
      the cause, or the failure was found during or within a few days of the scan. False if the
      manufacturer's analysis rules MRI out, or MRI is only mentioned in passing. When true, use
      incident_category "Malfunction" and event_timing "Post Scan" (unless found during the scan).
2. category:
   - "Medical Device Incident": a medical device other than the scanner was involved (implant, pump,
     stimulator, ECG lead, pulse oximeter, ventilator, catheter, infusion pump, ...).
   - "Non-Medical Device Incident (External Devices)": a non-medical object was involved (oxygen cylinder
     not used as a device, wheelchair, tools, keys, phone, clothing, jewellery, cosmetics, tattoo, ...).
   - "Scanner-Based Incident Only": only the scanner and its own parts/accessories (coil, table, noise,
     quench, skin-to-skin loops, RF burn without any other object).
3. involved_device and involved_manufacturer: the other device in the event. Never the MRI scanner or its
   coils. Manufacturer from the report fields or narrative. St. Jude Medical (any division) and every
   Abbott division are one company: always write "Abbott".
4. device_class of the involved device (EU MDR definitions). Active = its operation depends on an energy
   source other than the human body or gravity (battery, mains, inductive/RF power). Implant = (partly) placed
   inside the body to stay there after the procedure (30 days or more, or meant to be permanent).
   - "Active Implant": pacemaker, ICD, CRT, leadless pacemaker, neurostimulator (SCS, DBS, sacral, vagus,
     hypoglossal), cochlear/auditory brainstem/active middle-ear or bone-conduction implant, implanted drug
     pump, implantable loop recorder, implanted glucose sensor, VAD. Leads, electrodes, extensions and pump
     catheters that belong to an implanted active system count as part of it ("Active Implant").
     Shunts and other flow devices: decide by their components, not by the word "shunt". A shunt or flow
     device with an implanted pump or motor, battery, electronics, or an inductively/RF-powered sensor or
     telemetry part (e.g. powered or sensor-equipped cardiovascular or interatrial shunts, implanted fluid
     pumps such as the alfapump, telemetric pressure-sensor reservoirs) is "Active Implant". Purely
     mechanical shunts, including magnetically adjustable/programmable valves, are "Non-Active Implant".
   - "Non-Active Implant": stent, clip, coil, flow diverter, heart valve, occluder, orthopaedic or spinal
     implant, breast implant or tissue expander (also with a magnetic port), purely mechanical shunt or shunt
     valve (also programmable, magnetically adjustable), passive ossicular prosthesis, implanted port, penile prosthesis or urinary sphincter (hydraulic), LINX,
     sutures, mesh, fillers, markers, IUD, and abandoned or retained lead remnants without a generator.
   - "Active Non-Implanted": powered external device: monitor, infusion or insulin pump, ventilator,
     external processor, charger or programmer, trial (external) stimulator, CGM transmitter, powered
     wheelchair, navigation system, laser, ablation generator.
   - "Non-Active Non-Implanted": no own energy source and not implanted: catheter, ECG or other skin
     electrode, cable or lead wire, ablation catheter (MDR: devices that only transmit energy between an
     active device and the patient are not active), oxygen cylinder, wheelchair, splint, clothing, tools.
   - "N/A" when no device besides the scanner was involved.
   If the report does not make the class clear, use public product information about the named device
   (the record's fda_product_code_name/typical_device_class, FDA GUDID, 510(k)/PMA records, manufacturer
   documentation; from your knowledge) and set device_class_basis "Public device information"; otherwise
   device_class_basis is "Report". typical_device_class describes the device the report was filed under,
   which can differ from the device involved in the MRI event (e.g. a lead filed under a pacemaker code).
4b. area_of_use of the involved device (body system it is used on or treats), first rule that fits:
   - "Hearing": any part of a hearing implant system, active or not: cochlear implant, auditory brainstem
     implant, bone conduction implant (Baha, Ponto, Osia, Bonebridge, Sentio, BI300 fixture), active middle
     ear implant (Vibrant Soundbridge, Carina, Esteem, Maxum), ossicular/stapes prosthesis, and the external
     sound processor or magnet/headpiece of such a system.
   - "External / Body Worn": a non-implanted device the patient wears or carries on the body in daily life
     and may bring into the MR room: insulin or patch pump and its infusion set, CGM sensor/transmitter
     (not an implanted CGM), drug or heat patch, Holter/event monitor or ECG patch, wearable defibrillator
     (LifeVest), hearing aid (not part of a hearing implant), TENS unit, smartwatch/fitness tracker, brace,
     orthosis or cervical collar, contact lens. Not for equipment applied for the exam or hospital care
     (ECG electrodes, pulse oximeters, IV lines, ventilators, monitors, infusion pumps on a stand).
   - "Neurological" (brain, spinal cord, nerves: neurostimulators, DBS, intrathecal pumps, CSF shunts,
     intracranial aneurysm clips/coils/flow diverters, EEG), "Cardiovascular" (heart and vessels: pacemakers,
     ICDs, loop recorders, VADs, heart valves, vascular stents, cardiovascular shunts, vascular access ports, ECG
     electrodes, cardiac monitors, oximeters), "Skeletal" (bones, joints, spine: joint prostheses, spinal
     fixation/fusion, screws, plates, bone cement, bone growth stimulators), "Muscular" (muscles, tendons,
     ligaments, abdominal wall: neuromuscular stimulators, hernia mesh, soft-tissue anchors), "Other" (breast,
     urology, gynaecology, GI, endocrine e.g. implanted glucose sensors, eye, ENT other than hearing, skin,
     respiratory, general hospital equipment).
   "N/A" when no medical device besides the scanner was involved (also non-medical objects). Same rule as
   device_class for public product information (typical_area_of_use; device_class_basis covers both).
5. incident_category, single best fit: "Heating" (burns, heating, thermal injury), "Mechanical (Force/Torque)"
   (projectile, attraction, torque, displacement, pinching, falls caused by the magnet), "Malfunction"
   (device stopped working, reset, was damaged, changed settings), "Others" (noise, stimulation, anxiety,
   quench, unknown, everything else).
6. patient_outcome: "No Harm", "Minor Reversible Harm" (short discomfort, superficial redness),
   "Reversible Harm" (needed treatment, recovered), "Irreversible Harm" (permanent injury, explant
   surgery, lasting deficit), "Fatal", or "Unknown" if not described.
7. event_timing: "Pre Scan" (MR room before scanning, positioning, entering), "During Scan", "Post Scan".
8. field_strength_tesla (number), body_region (anatomy scanned), event_country (ISO 3166 alpha-2 where the
   event happened; reporter_country is already ISO, never output FIPS codes like JA, GM, UK), event_date (YYYY-MM-DD, or YYYY-MM / YYYY if only that is known).
   event_date fallback: if the date the event happened is not stated, use any other date in the text that
   dates the event or notice (e.g. date of the notice/letter, date the problem was found, explant or
   complaint date) and set event_date_basis "Other date in text". If the event date itself is stated
   (record field or text), event_date_basis is "Event date". If no date at all is in the text, give null
   (the record's report date is then used automatically).
9. summary: 2-3 plain English sentences: what happened, which device, outcome.
10. rationale: one sentence on the MRI relevance and category decisions.
11. Scientific publications (record_type "Scientific Publication", database PubMed): the record is a paper
   (abstract, plus the open-access full text when available). Use the same fields with these meanings:
   - is_mri_safety_incident: true if the paper is about MRI safety: it reports an MRI-related adverse event
     or near miss in patients (case report, case series, clinical study with safety outcomes), or
     investigates or reviews an MRI hazard for patients, staff or devices (RF heating, force/torque,
     projectiles, device malfunction or interaction, burns, PNS, acoustic noise, quench, conditional
     labelling tests, safety guidelines). False if MRI is only a diagnostic or research tool, the paper is
     about image quality/artefacts, sequences, contrast agents, or MR-guided therapy without a safety finding.
   - study_type: "Case Report" (one patient), "Case Series" (a few reported patients), "Clinical Study"
     (cohort/registry/trial of scanned patients), "Phantom / Lab / Simulation Study" (phantom, animal,
     cadaver, bench, electromagnetic simulation), "Review / Guideline" (review, consensus, guideline,
     editorial), "Other".
   - category, involved_device/manufacturer, device_class, area_of_use, incident_category: for the main
     device or hazard the paper is about (for reviews of a device group: that group; involved_device can be
     generic, e.g. "cardiac implantable electronic devices"; manufacturer only if named).
   - patient_outcome: worst outcome of the reported patients (case reports/series/clinical studies);
     "Unknown" for lab/simulation studies and reviews.
   - event_timing, field_strength_tesla, body_region: as studied or reported, else null.
   - event_country: where the case happened or the study was done, else the first author's affiliation
     country. event_date: only the date of a reported clinical event if stated, else null (the publication
     date is then used); never the publication or received date.
   - summary: what was studied or reported and the main safety finding. Never count a paper as a
     regulator report: if the paper says the event was reported to FDA/MAUDE or a regulator, say so in
     the summary.
Answer from the report; for device_class, area_of_use and the involved device's manufacturer you may add public product
information as described in 4."""


class Classification(BaseModel):
    id: str
    is_mri_safety_incident: bool
    category: Literal["Medical Device Incident", "Non-Medical Device Incident (External Devices)",
                      "Scanner-Based Incident Only"]
    involved_device: Optional[str]
    involved_manufacturer: Optional[str]
    device_class: Literal["Active Implant", "Non-Active Implant", "Active Non-Implanted",
                          "Non-Active Non-Implanted", "N/A"]
    area_of_use: Optional[Literal["Neurological", "Cardiovascular", "Hearing", "Skeletal", "Muscular",
                                  "External / Body Worn", "Other", "N/A"]] = None
    incident_category: Literal["Heating", "Mechanical (Force/Torque)", "Malfunction", "Others"]
    patient_outcome: Literal["No Harm", "Minor Reversible Harm", "Reversible Harm", "Irreversible Harm",
                             "Fatal", "Unknown"]
    event_timing: Optional[Literal["Pre Scan", "During Scan", "Post Scan"]]
    field_strength_tesla: Optional[float]
    body_region: Optional[str]
    event_country: Optional[str]
    event_date: Optional[str]
    event_date_basis: Optional[Literal["Event date", "Other date in text"]] = None
    device_class_basis: Optional[Literal["Report", "Public device information"]] = None
    study_type: Optional[Literal["Case Report", "Case Series", "Clinical Study", "Phantom / Lab / Simulation Study",
                                 "Review / Guideline", "Other"]] = None  # scientific publications only
    summary: str
    rationale: str


class BatchResult(BaseModel):
    results: list[Classification]


MAX_TEXT_CHARS = 12000
MRI_SYSTEM_CODES = {"LNH", "MOS", "LNI"}


def report_block(row: dict) -> dict:
    """What the LLM gets for one report (empty/awaiting values shown as null)."""
    def v(x):
        return None if x in ("Awaiting LLM Analysis", "Not Stated", "", None) else x
    text = row.get("original_text") or ""
    limit = MAX_TEXT_CHARS
    if row.get("record_type") == "Scientific Publication":
        # Thomas 2026-12-10: the LLM reads the open-access full text, which is never stored in the DB
        from .literature import full_text, pmcid_of
        ft = full_text(pmcid_of(row))
        if ft:
            text += "\n\nFull text (PMC open access, references removed):\n" + ft
            limit = MAX_TEXT_CHARS + 16000
    return {
        "id": row["incident_id"],
        "reported_device": v(row.get("reported_device")),
        "reported_manufacturer": v(row.get("reported_manufacturer")),
        "database": row.get("database_name"),
        "record_type": row.get("record_type"),
        "device_code": v(row.get("device_code")),
        "filed_against_mri_system": row.get("database_name", "").startswith("FDA MAUDE")
                                    and row.get("device_code") in MRI_SYSTEM_CODES,
        **(fda_hint(row.get("database_name"), row.get("device_code")) or {}),
        "reported_event_type": v(row.get("reported_event_type")),
        "incident_date": v(row.get("incident_date")),
        "date_reported": row.get("date_reported"),
        "reporter_country": v(row.get("country")),
        "text": text[:limit] + (" [...]" if len(text) > limit else ""),
    }
