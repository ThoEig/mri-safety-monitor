# MRI incident database: shared table `incidents` (layout v5, source-neutral)

The code definition is in `mri_pipeline/db.py` (`COLUMNS`). Every source writes one row per record into the same Turso table.
All columns are TEXT.

| Column | Meaning / allowed values |
|---|---|
| incident_id | Primary key: `<SOURCE>-<database_identifier>`, e.g. `MAUDE-841436`, `MHRA-2026/011/002/601/128` |
| database_name | e.g. `FDA MAUDE (via openFDA device/event)`, `UK MHRA Field Safety Notices` |
| database_identifier | The source's own ID (FDA: MDR report key; MHRA: reference number) |
| record_type | `Incident Report` / `Recall / FSN` (Thomas 2026-12-10: recalls and field safety notices are one category; old values in record_type_backup_2026-12-10.json) / `Scientific Publication` (PubMed papers literature.py, ISMRM abstracts ismrm_abstracts.py; never counted as incidents on the dashboard) |
| report_link | URL of the record (MHRA: the notice PDF) |
| link_verified, link_checked_at | `Verified` / `Failed`, ISO timestamp; NULL = not checked |
| incident_date, incident_date_source | Event date (FSN: the FSN date). Source = `Original` / `LLM` (event date found by LLM) / `LLM (other date in text)` (e.g. notice or complaint date) / `Report date` (fallback to date_reported, prompt v7+) / `n/a` / `Awaiting LLM` |
| date_reported | Date the source received or published the record (ISO date) |
| country, country_source | ISO 3166-1 alpha-2 country code (MHRA: `GB`) + source. FDA FIPS codes (JA, GM, UK...) are converted to ISO by countries.py on load; source stays `Original` |
| reported_event_type | The source's own classification (FDA: Death/Injury/Malfunction/Other; MHRA: e.g. `Field Safety Notice`) |
| reported_device | Device as named in the source (brand / generic / model) |
| reported_manufacturer | Manufacturer as named in the source |
| device_code | The source's device code if any (FDA product code, GMDN ...), else `Not Stated` |
| mri_incident | `Awaiting LLM Analysis` (queued for the daily LLM run), `Yes`, `No`. Keyword-rejected records are not stored. |
| involved_device(+_source), involved_manufacturer(+_source) | Device involved in the MRI issue (never the MRI scanner). involved_manufacturer is normalised by `manufacturers.py`: St. Jude Medical and all Abbott divisions = `Abbott` (Thomas 2026-12-10); the raw name stays in reported_manufacturer |
| category | Medical Device Incident / Non-Medical Device Incident (External Devices) / Scanner-Based Incident Only |
| device_class | Active Implant / Non-Active Implant / Active Non-Implanted / Non-Active Non-Implanted / N/A. EU MDR: active = depends on an energy source other than the body or gravity; leads/catheters of an implanted active system = Active Implant; abandoned lead remnants = Non-Active Implant; external parts that only pass energy (ECG electrodes, ablation catheters) = Non-Active (prompt v8, Thomas 2026-12-10); shunts by component: with pump/battery/electronics/telemetric sensor = Active Implant, purely mechanical (also magnetically adjustable) = Non-Active (prompt v11, 2026-12-11) |
| device_class_source | `LLM` / `LLM (public device info)` (LLM used FDA product code, GUDID, 510(k)/PMA or manufacturer info) / `Rule (FDA product code)` / `Rule (implant system part)` (deterministic fixes, tools/device_class_backfill.py) / `Awaiting LLM Analysis` / `n/a`. FDA product code table: `mri_pipeline/product_codes.json` (also given to the LLM as a hint) |
| area_of_use, area_of_use_source | Body system the involved device is used on: Neurological / Cardiovascular / Hearing (any part of a hearing implant system: cochlear, ABI, bone conduction, middle ear, ossicular prostheses, sound processors) / Skeletal / Muscular / External / Body Worn (non-implanted devices the patient wears: insulin pumps, CGMs, hearing aids, patches, Holter, LifeVest, TENS, braces) / Other / N/A (no medical device) (Thomas 2026-12-10, prompt v9; Hearing + External / Body Worn 2026-12-11, prompt v11). Source: `Rule (FDA product code)` / `Rule (device name)` (mri_pipeline/area_rules.py; also applied after every LLM answer in classify.py) / `Rule (report summary)` / `LLM` / `LLM (public device info)` / `LLM (from summary)` / `Awaiting LLM Analysis` / `n/a`. Backfill 2026-12-11: tools/area_refine_2026-12-11.py, backup area_refine_backup_2026-12-11.json |
| incident_category | Heating / Mechanical (Force/Torque) / Malfunction / Others |
| patient_outcome(+_source) | No Harm / Minor Reversible Harm / Reversible Harm / Irreversible Harm / Fatal / Unknown |
| event_timing | Pre Scan / During Scan / Post Scan |
| field_strength_tesla, body_region | As stated, else `Not Stated` |
| llm_summary, llm_rationale, llm_model, llm_analysed_at | Filled by the daily LLM run |
| original_text | Full original text, unchanged (MHRA: the letter text; PubMed: bibliographic header + ABSTRACT only, the full paper is never stored) |
| study_type | Publications only: Case Report / Case Series / Clinical Study / Phantom / Lab / Simulation Study / Review / Guideline / Other (LLM, prompt v10+). NULL for other sources |
| doi, authors, journal | Publications only (authors = first 6, "et al.") |
| linked_records, linked_rationale | Ids of records that very likely describe the SAME incident / field action / study ("ID1; ID2") and the LLM's one-line reasons ("ID: reason || ..."). Written only by linking.py after a strict LLM verdict "same" (Thomas 2026-12-10: any doubt keeps records separate). NULL = no link. Candidate pairs and verdicts: table link_candidates |
| text_basis | Publications only: `Full text (PMC open access)` (the LLM gets the PMC full text, fetched on the fly, capped at 15k chars) / `Abstract only` |

## Rules for a new source loader
- Fill the source fields directly; mark `incident_date_source`, `country_source`, `involved_*_source`, `patient_outcome_source` as `Original` when the source states the value.
- For every MRI-relevant record, set `mri_incident` and all LLM fields (`category`, `device_class`, `incident_category`, `event_timing`, `field_strength_tesla`, `body_region`, `llm_summary`, `llm_rationale`, `llm_model`, `llm_analysed_at`) and any sourced field the source doesn't state to `Awaiting LLM Analysis` (with source `Awaiting LLM`). The daily LLM job then picks the record up automatically.
- Use `Not Stated` for source fields the record doesn't have.
- **Insert-only** (Thomas, 2026-12-09): write rows with `db.insert_sql(row)` (`ON CONFLICT(incident_id) DO NOTHING`). An extraction never overwrites data already pulled: an existing incident_id is skipped, with its original text, source fields and LLM results untouched. Only the LLM job (classify.py) and link verification (NULL -> Verified/Failed) update existing rows. Exception (Thomas, 2026-12-10): the FDA extraction (`extract_job.upsert_batch(refresh=True)`) detects source revisions (report text, event type, device, manufacturer, product code changed) and then updates only the "Original" cells of that row and sets `mri_incident` back to "Awaiting LLM Analysis" for re-analysis; LLM cells are left until the LLM overwrites them.
- Database access: `mri_pipeline/store.py` (Turso over HTTP; needs TURSO_DATABASE_URL / TURSO_AUTH_TOKEN).
