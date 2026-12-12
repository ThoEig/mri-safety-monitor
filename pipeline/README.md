# Pipeline modules (details per source)

How to install and run everything: see the main [README](../README.md). Database layout: [SCHEMA.md](SCHEMA.md).
Each section below names the module; the CLI name of each source is in `mri sources`
(e.g. `mri extract swissmedic --backfill` runs `swissmedic_fsn.py --backfill`). Commands written as
`python -m mri_pipeline.<module> ...` still work and do the same as `mri extract <source> ...`.

## Extraction frequency

* openFDA limits: 240 requests/min; 1,000 requests/day without a key, 120,000/day with a free key.
  Without a key openFDA also refuses more than 100 records per request.
* The client waits 0.5 s between calls (max 120/min, half the limit) and backs off on 429/5xx.
* openFDA refreshes the device event data about weekly (`meta.last_updated`), but a **monthly**
  incremental run is enough for this project. It re-pulls the last 90 days of `date_received` to pick up late and
  supplemental reports; rows already classified by the LLM are not re-billed.
* Full backfill (about 123k candidate reports, 1992 to today): about 125 requests with a key,
  about 1,250 without (more than one day's quota).

## Known limits

* MAUDE has no reliable "event country" field. `country` is `reporter_country_code`; it uses
  FDA/FIPS-style codes (JA = Japan, GM = Germany, CH = China), so it needs mapping to ISO before
  charts. The LLM fills it from the narrative when empty.
* `incident_date` (`date_of_event`) is often missing or estimated; `date_received` is always present.
* Manufacturer narratives often paste labelling text ("heating may develop during an MRI
  procedure"), which fools the rules. That is why the LLM step is the decider.

## Health checks (safety net): `mri_pipeline/health.py` + `health_sources.py`

    python -m mri_pipeline.health all  [--dry-run] [--max-letters 300]   # mid-month check, every source
    python -m mri_pipeline.health fda  [--dry-run] [--max-requests 250]
    python -m mri_pipeline.health mhra [--dry-run] [--max-letters 150] [--refresh-days 730]
    python -m mri_pipeline.health integrity swissmedic bfarm igj ansm hpra coded pmda pubmed fda-recall ismrm

One scheduled run on the 15th checks every source (Thomas 2026-12-12), looking back 2 years where late
additions are possible. All checks are insert-only: missing records are inserted with the source's own
extraction code; rows only in Turso are reported, never deleted. One failing source does not stop the others;
the run ends with a `SUMMARY` block (one line per source).

- **FDA**: one openFDA `count=date_received` request on the extraction's MRI search gives hits per day. Months before the extraction frontier are re-verified when never checked, when openFDA's count changed, or when Turso lost rows: the month is re-fetched, `rules.normalise` applied, and missing candidates are inserted with `extract_job.upsert_batch`.
- **MHRA**: every weekly GOV.UK FSN page is listed; notices neither in `incidents` nor with a verdict in `health_seen` go through `mhra_fsn.process_notice` (same steps as `run()`), MRI-obvious titles first. `run()` itself records verdicts in `health_seen`.
- **integrity** (Turso only): per database row count vs last check (insert-only, so it must never drop), empty identifier/text/link/state, unknown `record_type`, malformed or future `date_reported`, duplicate identifier+date.
- **Swissmedic, BfArM, IGJ, ANSM, HPRA** (`check_listed`): the source's notice list for the last 2 years; notices neither in `incidents` nor with a verdict in `health_seen` go through the extraction's per-notice steps (MRI-obvious titles first, `--max-letters` budget, rest next run). ANSM/HPRA notices before 2026-12-09 were all letter-checked by their backfills and are recorded as `backfill_checked` without a download. Stored rows the source no longer lists are reported (Swissmedic: confirmed by one API request first).
- **FDA recalls, ANVISA + Health Canada, PMDA, PubMed, ISMRM**: read completely (PubMed: PMID list of all years; ISMRM: last 2 programmes) and compared by identifier. PubMed book chapters (StatPearls) are reported as not importable.
- Tables: `health_ledger` (per source+month/week; `integrity` rows hold per-database counts), `health_seen` (per notice verdicts), `health_runs` (run log). `--dry-run` writes nothing.

## European Field Safety Notice jobs (added 2026-12-09)
- `mri_pipeline/swissmedic_fsn.py`: Swissmedic FSCA list (CH). Public API at fsca.swissmedic.ch, history since 2005 (`--backfill` uses keyword search). Uses the curl binary because the site's firewall rejects Python HTTP clients.
- `mri_pipeline/bfarm_fsn.py`: BfArM (DE). Forward-only: public listing shows ~500 newest notices; archive search is blocked for scripts. English letter if available, else German; scanned PDFs have no text.
- `mri_pipeline/igj_fsn.py`: IGJ (NL). RSS search API, 20 hits per MRI term; not a complete history.
- All write `record_type = Field Safety Notice`, ids `SWISSMEDIC-<ref>`, `BFARM-<ref>`, `IGJ-<fsn path>`, LLM fields `Awaiting LLM Analysis`. Runs monthly inside the combined "MRI DB: monthly extraction (all databases)" task (3rd, 04:23 Berlin).
- `mri_pipeline/ansm_fsn.py`: ANSM "Informations de sécurité" (FR), added 2026-12-09. One .xls export lists all ~5,500 medical-device notices since 2018; each notice page links the manufacturer letter PDF. Title/intro keywords first, else letter text. IDs `ANSM-<page slug>`, database_identifier = ANSM R-number. Monthly: `python -m mri_pipeline.ansm_fsn --since <date 45 days back>` (default).
- `mri_pipeline/hpra_fsn.py`: HPRA monthly FSN summaries (IE), added 2026-12-09. Pages since Jan 2024, PDFs on assets.hpra.ie. IDs `HPRA-<yyyy-mm>-<pdf name>`. Monthly: `python -m mri_pipeline.hpra_fsn` (re-checks the last 3 monthly pages; insert-only).

## Coded-only incident databases (added 2026-12-09): `mri_pipeline/coded_incidents.py`
- Brazil ANVISA tecnovigilância open-data CSV (dados.anvisa.gov.br) and Health Canada MDI full extract (hpr-rps.hres.ca/files/extract.zip). Both are full snapshots with **no narrative text**.
- Kept: ANVISA product name "EQUIPAMENTO DE IMAGEM POR RESSONÂNCIA MAGNÉTICA (IRM)"; Health Canada devices with preferred-name code 90LNH/90MOS/90VIM/90WRT (MR systems, coils, magnets). Implants in an MRI cannot be found (no text).
- Rows: record_type `Incident Report`, IDs `ANVISA-<NU_NOTIFICACAO>` / `HC-MDI-<INCIDENT_ID>`, mri_incident `Yes`, all LLM fields `n/a`, llm_model `n/a (coded source data, no text)` (Thomas, 2026-12-09), so the daily LLM job skips them. original_text = all coded fields as "key: value" lines.
- Monthly: `python -m mri_pipeline.coded_incidents` (re-reads both files, inserts new IDs only). First load 2026-12-09: 80 ANVISA + 99 Health Canada.

## Japan PMDA JAMDER (added 2026-12-09): `mri_pipeline/pmda_jamder.py`
- PMDA "医療機器不具合データベース" (JAMDER) case line lists, Apr 2004 onward, via the search app on www.info.pmda.go.jp/asearch (EUC-JP forms, curl, 2.5 s between requests). Terms accepted by Thomas 2026-12-09: **cite "PMDA JAMDER" as the source on the dashboard**, keep load light, report serious new health risks to PMDA.
- Kept: all cases of the MR scanner generic names (超電導磁石式/永久磁石式全身用MR装置) + cases of any device whose short text mentions MRI/MR. Fields: fiscal year, sex, age band, outcome, generic name, device status, adverse event (Japanese). No manufacturer, brand, exact date or case ID.
- IDs `PMDA-<fiscal year>-<sha1 of case fields>[-n]`; date_reported = fiscal year only ("2025"); country JP; all LLM fields `Awaiting LLM Analysis` (the nightly LLM job translates and classifies).
- Monthly: `python -m mri_pipeline.pmda_jamder` (~25 requests, insert-only). First load 2026-12-09: 103 rows.

## Scientific publications (added 2026-12-10): `mri_pipeline/literature.py`
- PubMed E-utilities search for MRI safety papers (MeSH "MRI/adverse effects", MR conditional/safety wording, MRI-titled implant/device papers with a hazard word, MRI burns/projectiles; contrast-agent papers excluded). ~4,600 papers 1980s-2026; about half are expected to be MRI safety relevant after the LLM.
- Rows: record_type `Scientific Publication`, database_name `PubMed`, ids `PUBMED-<PMID>`, link to pubmed.ncbi.nlm.nih.gov, date_reported = publication date, reported_event_type = PubMed publication types, plus study_type/doi/authors/journal/text_basis. LLM fields `Awaiting LLM Analysis`, so the nightly Claude run and the Gemini runs pick them up (prompt v10 rule 11).
- Storage rule (Thomas): only link + abstract stored. For open-access papers (`text_basis` = Full text) `llm.report_block` fetches the PMC full text at analysis time (`literature.full_text`, in-memory cache only).
- Europe PMC (www.ebi.ac.uk) is allowed in the env but answered in 15-40 s per call on 2026-12-10, so PMC via eutils is used.
- Monthly: `python -m mri_pipeline.literature` (papers added in the last 45 days, insert-only), inside the combined monthly task. Backfill: `--backfill` (done 2026-12-10: 4,577 rows, 885 with OA full text).

## FDA device recalls (added 2026-12-10): `mri_pipeline/fda_recall.py`
- openFDA device/recall: MR system/coil product codes (LNH, MOS, LNI) plus any recall whose product description or reason mentions MRI / magnetic resonance / MR conditional. One row per recall event (res_event_number), all products listed in original_text; recall class from device/enforcement. IDs `FDA-RECALL-<event>`, record_type `Recall`, country US, incident_date = recall initiation date. First load 2026-12-10: 400 events (1,221 products). Monthly: `python -m mri_pipeline.fda_recall` (~5 requests, insert-only).

## ISMRM abstracts (added 2026-12-10): `mri_pipeline/ismrm_abstracts.py`
- Public ISMRM program session pages 2015+ (title, authors, public synopsis); link to archive.ismrm.org/<year>/<number>.html (public two years after the meeting). Kept: safety sessions or "Keywords: Safety" or safety words in the title. IDs `ISMRM-<year>-<number>`, record_type `Scientific Publication`, text_basis `Abstract only`. Env allows www.ismrm.org, archive.ismrm.org, cds.ismrm.org (cds abstracts need a login, not used). From 2026 the program is on echo.ismrm.org (env allows it): `parse_echo_session` reads its public session pages automatically when the www program page has no session links; links go to the public echo abstract page. Monthly: `python -m mri_pipeline.ismrm_abstracts` (this and last year, skipped when already loaded; ~400-600 pages at 1/s when a new program appears).

## Linked records (added 2026-12-10): `mri_pipeline/linking.py`
- Strict duplicate linking, nothing merged or deleted. Rules propose pairs among MRI-related rows (same maker + same event date + category for incidents; same maker, <=180 days, different regulators for recalls/FSNs; case reports vs incidents; ISMRM abstract vs PubMed paper), max 5 per record, table `link_candidates`. LLM verdict same/different/unsure (LINK_SYSTEM); only "same" writes `linked_records` on both rows. Runs automatically at the start of every `llm_gemini run` (candidates at most every 3 h, then <=90 s of verdicts). Claude: `linking next --n 40 --out pairs.json` then `linking apply --in verdicts.json`. 2026-12-10: 586 candidates, 15 checked by Claude (6 same).
