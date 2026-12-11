"""Registry of the database extractions. Each source is one module with its own `main(argv)`; the CLI
(`mri extract <source> ...`) and the monthly job call them from here. Arguments after the source name go to the
module unchanged, so every option in the module's --help works (e.g. --since, --backfill, --dry-run, --dump).

To add a source: write the module (see SCHEMA.md: insert-only, record_type, ids <PREFIX>-<id>), add one line below.
"""
from __future__ import annotations

import importlib
from dataclasses import dataclass, field
from datetime import date, timedelta


def _days_ago(n: int) -> str:
    return (date.today() - timedelta(days=n)).isoformat()


@dataclass
class Source:
    name: str
    module: str
    title: str
    monthly_args: callable = field(default=lambda: [])   # arguments the monthly job passes
    backfill_args: list = field(default_factory=list)     # arguments for a first full load
    needs: str = ""                                       # extra system tools / notes

    def main(self, argv: list[str] | None = None):
        mod = importlib.import_module(f"mri_pipeline.{self.module}")
        return mod.main(list(argv or []))


# Order = order of the monthly job (Thomas 2026-12-09/10).
SOURCES = [
    Source("fda", "extract_job", "FDA MAUDE device adverse event reports (openFDA, US)",
           lambda: ["--start", _days_ago(730)], ["--start", "1992-01-01", "--max-requests", "100000"],
           "free OPENFDA_API_KEY strongly recommended"),
    Source("mhra", "mhra_fsn", "UK MHRA field safety notices (GOV.UK weekly pages)",
           lambda: ["--since", _days_ago(45)], ["--since", "2013-01-01"]),
    Source("swissmedic", "swissmedic_fsn", "Swissmedic FSCA list (CH)",
           lambda: ["--since", _days_ago(45)], ["--backfill"], "needs the curl program"),
    Source("bfarm", "bfarm_fsn", "BfArM field corrective actions (DE, newest ~500 only)",
           lambda: ["--since", _days_ago(45)], ["--since", "2000-01-01"]),
    Source("igj", "igj_fsn", "IGJ field safety notices (NL, RSS search)"),
    Source("ansm", "ansm_fsn", "ANSM informations de sécurité (FR, since 2018)",
           lambda: ["--since", _days_ago(45)], ["--backfill"]),
    Source("hpra", "hpra_fsn", "HPRA monthly FSN summaries (IE, since 2024)",
           lambda: [], ["--from", "2024-01"]),
    Source("coded", "coded_incidents", "Brazil ANVISA + Health Canada MDI (coded data, no text)"),
    Source("pmda", "pmda_jamder", "Japan PMDA JAMDER case lists (cite 'PMDA JAMDER')", needs="needs the curl program"),
    Source("pubmed", "literature", "PubMed scientific publications",
           lambda: ["--since", _days_ago(730)], ["--backfill"]),
    Source("fda-recall", "fda_recall", "FDA device recalls (openFDA)"),
    Source("ismrm", "ismrm_abstracts", "ISMRM meeting abstracts (2015+)", lambda: [], ["--backfill"]),
]
BY_NAME = {s.name: s for s in SOURCES}
