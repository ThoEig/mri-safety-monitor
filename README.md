# MRI Safety Incident Monitor

Collects MRI safety incidents from regulator databases (FDA MAUDE, UK MHRA, Swissmedic, BfArM, IGJ, ANSM, HPRA,
ANVISA, Health Canada, Japan PMDA, FDA recalls) and the literature (PubMed, ISMRM), lets an LLM classify them, and
shows them on a dashboard. Live site: https://thoeig.github.io/mri-safety-monitor/

Everything also runs on your own machine: a Windows/macOS/Linux desktop, a Raspberry Pi 4/5 (64-bit OS) or a
Synology NAS, with either the Turso cloud database or a local SQLite file.

| Folder | What |
|---|---|
| `pipeline/mri_pipeline/` | Python package: one module per database extraction, the LLM pathways, linking, health checks, CLI `mri` |
| `export/`, `site/` | Dashboard: database export to static JSON + plain HTML/JS site |
| `Dockerfile`, `docker-compose.yml` | Container for amd64 and arm64 (scheduler + dashboard) |
| `.env.example` | All settings |

## 1. Install

### Option A: plain Python (desktop or Raspberry Pi)
Needs Python 3.10+ and `curl` (Raspberry Pi OS / Debian / Ubuntu: `sudo apt install python3 python3-venv curl git`).

    git clone https://github.com/ThoEig/mri-safety-monitor.git && cd mri-safety-monitor
    bash scripts/install.sh            # venv in .venv, installs the `mri` command, creates .env
    source .venv/bin/activate
    nano .env                          # choose the database, add keys (see section 2)

Windows (PowerShell): `py -m venv .venv; .venv\Scripts\activate; pip install -e pipeline; copy .env.example .env`.
curl ships with Windows 10/11.

### Option B: Docker (Raspberry Pi, Synology, any PC)

    git clone https://github.com/ThoEig/mri-safety-monitor.git && cd mri-safety-monitor
    mkdir -p data && cp .env.example data/.env && nano data/.env    # in Docker use MRI_SQLITE=/data/mri.sqlite
    docker compose up -d --build       # scheduler + dashboard on http://<machine>:8000

Add `INSTALL_CLAUDE=1 docker compose build` to include the Claude Code CLI for the Claude pathway.
A prebuilt image without Claude Code (amd64 + arm64) is published by the "Docker image" workflow at
`ghcr.io/thoeig/mri-safety-monitor:latest` once that workflow has run on `main`
(make the package public under GitHub > Packages, or `docker login ghcr.io` first).
Single commands: `docker compose run --rm scheduler extract fda --start 2025-01-01`.

Synology: Container Manager > Project > create from this folder's `docker-compose.yml`.
Raspberry Pi: use a 64-bit OS and keep `data/` on an SSD, not the SD card.

## 2. Settings (`.env`)

| Setting | Meaning |
|---|---|
| `MRI_SQLITE=data/mri.sqlite` | local database file (created with the full schema on first use) |
| `TURSO_DATABASE_URL`, `TURSO_AUTH_TOKEN` | Turso instead (only used when `MRI_SQLITE` is not set) |
| `OPENFDA_API_KEY` | free key; without it openFDA allows 1,000 requests/day |
| `GEMINI_API_KEY` | Gemini free tier (Google may use the data on the free tier) |
| `MRI_CLAUDE_ENABLED`, `MRI_CLAUDE_MODEL`, `MRI_CLAUDE_MAX_REPORTS`, `CLAUDE_CODE_OAUTH_TOKEN` | Claude pathway |
| `MRI_CRON_*`, `MRI_MONTHLY_SOURCES`, `MRI_NTFY_URL` | scheduler, push notifications |

Every command also takes `--db FILE` to use a local SQLite file for that run (`mri --db data/mri.sqlite ...`).
Settings are read from `.env` in the current folder, `~/.config/mri-safety/.env`, or the file in `MRI_ENV_FILE`.

**Moving off Turso:** `mri --db data/mri.sqlite db pull` copies all tables from Turso into the local file
(repeatable), then set `MRI_SQLITE` in `.env`. The dashboard and all jobs then run fully offline from the cloud.

## 3. Database extractions (one command each)

    mri sources                              # list
    mri extract fda --start 2025-01-01       # FDA MAUDE from a date (insert-only, safe to repeat)
    mri extract mhra --monthly               # with the monthly job's arguments
    mri extract swissmedic --backfill-all    # first full load of one source
    mri extract pmda --dry-run --dump x.json # most sources: test without writing
    mri extract all                          # every source, in the monthly order
    mri extract ansm --help                  # each source's own options

| Source | Command | Monthly arguments | First full load |
|---|---|---|---|
| FDA MAUDE | `mri extract fda` | `--start` 730 days back | `--start 1992-01-01` (~125 requests with key) |
| UK MHRA FSN | `mri extract mhra` | `--since` 45 days back | `--since 2013-01-01` (long; run in chunks with `--until`) |
| Swissmedic | `mri extract swissmedic` | `--since` 45 days | `--backfill` |
| BfArM | `mri extract bfarm` | `--since` 45 days | newest ~500 notices only |
| IGJ | `mri extract igj` | none | same |
| ANSM | `mri extract ansm` | `--since` 45 days | `--backfill` |
| HPRA | `mri extract hpra` | last 3 months | `--from 2024-01` |
| ANVISA + Health Canada | `mri extract coded` | full snapshot | same |
| PMDA JAMDER | `mri extract pmda` | none | same |
| PubMed | `mri extract pubmed` | `--since` 730 days | `--backfill` |
| FDA recalls | `mri extract fda-recall` | none | same |
| ISMRM abstracts | `mri extract ismrm` | this + last year | `--backfill` |

All extractions are insert-only: they never overwrite stored rows (the one exception: FDA revisions update only
"Original" cells and send the row back to the LLM queue). Details per source: [pipeline/README.md](pipeline/README.md).
In Python: `from mri_pipeline.sources import BY_NAME; BY_NAME["fda"].main(["--start", "2025-01-01"])`.

## 4. LLM analysis (each pathway on its own)

New rows wait with `mri_incident = "Awaiting LLM Analysis"`. Both pathways use the same prompt
(`llm.py`) and the same writer (`classify.py`), only touch rows still awaiting, and can run at the same time
(Claude oldest-first, Gemini newest-first).

    mri llm status                                   # queue size
    mri llm gemini run --max-seconds 3000            # Gemini free tier (+ strict duplicate linking first)
    mri llm claude check                             # is Claude Code signed in?
    mri llm claude run --max-reports 500             # Claude via the Claude Code CLI
    mri llm claude link                              # duplicate-link verdicts by Claude
    mri llm queue next --n 40 --out batch.json       # manual hand-off: any LLM or a person answers,
    mri llm queue apply --in answers.json --model "my model"   # then write the answers back

**Claude pathway (no API key, no extra bill).** `llm_claude.py` calls the Claude Code CLI in headless mode
(`claude -p`, no tools, JSON out), signed in with your Claude Pro/Max plan, so it counts against the plan's usage
limits like the cloud runs. It stops at the first usage-limit message and leaves the rest in the queue.
Setup once per machine:

    curl -fsSL https://claude.ai/install.sh | bash     # Claude Code, x86_64 and ARM64 (Raspberry Pi)
    claude                                             # sign in once (desktop with a browser)
    # headless Pi / NAS: on your desktop run `claude setup-token`, put the token in .env:
    # CLAUDE_CODE_OAUTH_TOKEN=...   (valid about a year), then `mri llm claude check`

Keep `MRI_CLAUDE_MAX_REPORTS` well below your plan's limits if you also use Claude yourself (default model
`haiku`: 20 reports per call). Set `MRI_CLAUDE_ENABLED=1` to let the scheduler run it nightly.

## 5. Dashboard on your machine

    mri dashboard export          # database -> data/www (site + JSON)
    mri dashboard serve           # http://localhost:8000, also reachable from your LAN (--bind 127.0.0.1 to stop that)

Same site as GitHub Pages; the export never puts a database key into the browser.

## 6. Scheduling

`mri run <job>` runs one job with a lock (no two jobs write at once), a log in `data/logs/` and an optional
ntfy push: `monthly`, `gemini`, `claude`, `health-fda`, `health-mhra`, `export`.

Either keep `mri scheduler` running (Docker does this; defaults below, change with `MRI_CRON_*`), or use cron:

    # crontab -e   (Raspberry Pi / Linux; adjust the path)
    23 4 3 * *   cd ~/mri-safety-monitor && .venv/bin/mri run monthly
    30 5 10 * *  cd ~/mri-safety-monitor && .venv/bin/mri run health-fda
    30 5 12 * *  cd ~/mri-safety-monitor && .venv/bin/mri run health-mhra
    8 */4 * * *  cd ~/mri-safety-monitor && .venv/bin/mri run gemini
    37 1 * * *   cd ~/mri-safety-monitor && .venv/bin/mri run claude
    17 6 * * *   cd ~/mri-safety-monitor && .venv/bin/mri run export

Windows: Task Scheduler with `C:\path\mri-safety-monitor\.venv\Scripts\mri.exe run monthly`, "Start in" = the
repository folder.

## 7. Dashboard on GitHub Pages (how the live site works)
Static website over the `incidents` table in the Turso database `mri-safety`.
A nightly job exports the table to JSON files and deploys the site; the browser never sees a database key.

#### Parts
- `export/export.py`: reads Turso over its HTTP API (paged by rowid) and writes
  - `site/data/incidents.json`: one compact, dictionary-encoded record per incident (~13 MB, ~2 MB gzipped)
  - `site/data/text/NNNN.json`: original report text, LLM rationale and detail fields, 400 records per file, loaded only when a record is opened
  - `site/data/meta.json`: export time and counts per source
- `export/manufacturers.py`: groups spellings of a manufacturer under one name for the filter (the name as stated stays visible). St. Jude Medical counts as Abbott; other acquisitions are not merged. Add a rule when a new spelling shows up.
- `site/`: plain HTML/CSS/JS, no build step, no external libraries. Filters, charts, list and detail all run on the exported JSON. Filter state is kept in the URL, so a filtered view can be shared as a link.
- `.github/workflows/nightly.yml`: daily 05:17 UTC (and on every push / manual run): export, then deploy to GitHub Pages.

### Run locally
    pip install -r export/requirements.txt
    TURSO_DATABASE_URL=... TURSO_AUTH_TOKEN=... python export/export.py site/data
    python -m http.server -d site 8000      # open http://localhost:8000

### Adding a new source
Nothing to change if the loader follows SCHEMA.md. Optionally add a short display name in `SOURCE_SHORT` in `export/export.py` and the source to the footer in `site/index.html`.

### Notes
- Default view: records confirmed MRI-related plus those awaiting LLM analysis; LLM-rejected records ("Not MRI-related") are hidden unless chosen in the MRI relevance filter.
- Year = year of the event, else the year reported. Rows without a usable year are left out of the year chart only.
- PMDA terms: the dashboard must cite "PMDA JAMDER" as the source (footer and each PMDA record).
- Turso reads: one full scan per night (~43k rows), far inside the free plan.
- Linked records (2026-12-10): `linked_records` (ids) from mri_pipeline/linking.py (strict LLM check). Groups are built in the browser (union of links); by default only the best record per group among the filtered rows is counted (Incident Report > FSN > Recall > Publication, then earliest); tick box "Also show linked duplicate records" (#linked=1).
- Scientific publications (record type "Scientific Publication", source PubMed, added 2026-12-10): excluded by the default Record type selection ("Regulator records"), never counted in the incident tiles, drawn in purple (list badge, own series in the year chart, study-type chart shown only when publications are selected). Columns `study_type`, `doi`, `authors`, `journal`, `text_basis` are exported for them; the title comes from the first line of `original_text`.
