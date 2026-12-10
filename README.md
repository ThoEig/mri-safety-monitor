# MRI Safety Incident Monitor (dashboard)

Static website over the `incidents` table in the Turso database `mri-safety`.
A nightly job exports the table to JSON files and deploys the site; the browser never sees a database key.

## Parts
- `export/export.py`: reads Turso over its HTTP API (paged by rowid) and writes
  - `site/data/incidents.json`: one compact, dictionary-encoded record per incident (~13 MB, ~2 MB gzipped)
  - `site/data/text/NNNN.json`: original report text, LLM rationale and detail fields, 400 records per file, loaded only when a record is opened
  - `site/data/meta.json`: export time and counts per source
- `export/manufacturers.py`: groups spellings of a manufacturer under one name for the filter (the name as stated stays visible). St. Jude Medical counts as Abbott; other acquisitions are not merged. Add a rule when a new spelling shows up.
- `site/`: plain HTML/CSS/JS, no build step, no external libraries. Filters, charts, list and detail all run on the exported JSON. Filter state is kept in the URL, so a filtered view can be shared as a link.
- `.github/workflows/nightly.yml`: daily 05:17 UTC (and on every push / manual run): export, then deploy to GitHub Pages.

## Run locally
    pip install -r export/requirements.txt
    TURSO_DATABASE_URL=... TURSO_AUTH_TOKEN=... python export/export.py site/data
    python -m http.server -d site 8000      # open http://localhost:8000

## Adding a new source
Nothing to change if the loader follows SCHEMA.md. Optionally add a short display name in `SOURCE_SHORT` in `export/export.py` and the source to the footer in `site/index.html`.

## Notes
- Default view: records confirmed MRI-related plus those awaiting LLM analysis; LLM-rejected records ("Not MRI-related") are hidden unless chosen in the MRI relevance filter.
- Year = year of the event, else the year reported. Rows without a usable year are left out of the year chart only.
- PMDA terms: the dashboard must cite "PMDA JAMDER" as the source (footer and each PMDA record).
- Turso reads: one full scan per night (~43k rows), far inside the free plan.
- Linked records (2026-12-10): `linked_records` (ids) from mri_pipeline/linking.py (strict LLM check). Groups are built in the browser (union of links); by default only the best record per group among the filtered rows is counted (Incident Report > FSN > Recall > Publication, then earliest); tick box "Also show linked duplicate records" (#linked=1).
- Scientific publications (record type "Scientific Publication", source PubMed, added 2026-12-10): excluded by the default Record type selection ("Regulator records"), never counted in the incident tiles, drawn in purple (list badge, own series in the year chart, study-type chart shown only when publications are selected). Columns `study_type`, `doi`, `authors`, `journal`, `text_basis` are exported for them; the title comes from the first line of `original_text`.
