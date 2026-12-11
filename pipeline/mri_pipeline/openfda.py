"""Polite client for the openFDA device adverse event endpoint (FDA MAUDE data).

openFDA limits (https://open.fda.gov/apis/authentication/):
  * without an API key: 240 requests/minute and 1,000 requests/day per IP
  * with a free API key: 240 requests/minute and 120,000 requests/day
  * one query can page at most 25,000 records with `skip`; 1,000 per request
    with a key, only 100 per request without one

So we page through narrow date windows (never more than 25k hits each), stay
well below the per-minute limit, and back off on HTTP 429 / 5xx.
"""
from __future__ import annotations

import os
import time
from datetime import date, timedelta
from typing import Iterator

import requests

BASE_URL = "https://api.fda.gov/device/event.json"
PAGE_SIZE_WITH_KEY = 1000  # openFDA max per request
PAGE_SIZE_NO_KEY = 100     # openFDA refuses limit>100 without an API key (API_KEY_MISSING)
MAX_SKIP = 25000          # openFDA hard cap on skip
MIN_INTERVAL_S = 0.5      # <= 120 req/min, half the openFDA limit

# Stage 1 (server-side) query: anything mentioning MRI in the narrative text,
# plus every report filed against an MR system / MR coil product code.
MRI_TEXT_TERMS = [
    '"MRI"', '"MRIS"', '"magnetic resonance"', '"MR scan"', '"MR scanner"',
    '"MR conditional"', '"MR unsafe"', '"MR safe"', '"MR environment"', '"NMR"',
]
MRI_SYSTEM_PRODUCT_CODES = ["LNH", "MOS", "LNI"]  # MR system, MR coil, MR spectroscopy


def mri_search_clause() -> str:
    text = " OR ".join(f"mdr_text.text:{t}" for t in MRI_TEXT_TERMS)
    codes = " OR ".join(MRI_SYSTEM_PRODUCT_CODES)
    return f"({text} OR device.device_report_product_code:({codes}))"


class QuotaReached(Exception):
    """Raised before exceeding our own request budget (e.g. openFDA's daily quota)."""


class OpenFDAClient:
    def __init__(self, api_key: str | None = None, min_interval_s: float = MIN_INTERVAL_S,
                 max_requests: int | None = None):
        self.max_requests = max_requests
        self.api_key = api_key or os.environ.get("OPENFDA_API_KEY")
        self.min_interval_s = min_interval_s
        self.page_size = PAGE_SIZE_WITH_KEY if self.api_key else PAGE_SIZE_NO_KEY
        self._last = 0.0
        self.requests_made = 0
        self.session = requests.Session()
        self.session.headers["User-Agent"] = "mri-safety-pipeline/0.1"

    def _get(self, params: dict) -> dict:
        if self.api_key:
            params = {**params, "api_key": self.api_key}
        for attempt in range(6):
            if self.max_requests and self.requests_made >= self.max_requests:
                raise QuotaReached(self.requests_made)
            wait = self.min_interval_s - (time.monotonic() - self._last)
            if wait > 0:
                time.sleep(wait)
            self._last = time.monotonic()
            r = self.session.get(BASE_URL, params=params, timeout=60)
            self.requests_made += 1
            if r.status_code == 404:  # openFDA answers 404 for "no matches"
                return {"meta": {"results": {"total": 0}}, "results": []}
            if r.status_code in (429, 500, 502, 503, 504):
                time.sleep(min(60, 2 ** attempt * 5))
                continue
            r.raise_for_status()
            return r.json()
        raise RuntimeError(f"openFDA kept failing for {params}")

    def count(self, search: str) -> int:
        return self._get({"search": search, "limit": 1})["meta"]["results"]["total"]

    def iter_window(self, start: date, end: date, extra: str | None = None) -> Iterator[dict]:
        """Yield all MRI-candidate reports received in [start, end]. Splits the
        window in half whenever it holds more than the 25k skip limit."""
        search = f"{mri_search_clause()} AND date_received:[{start:%Y%m%d} TO {end:%Y%m%d}]"
        if extra:
            search += f" AND {extra}"
        total = self.count(search)
        if total == 0:
            return
        if total > MAX_SKIP and end > start:
            mid = start + (end - start) // 2
            yield from self.iter_window(start, mid, extra)
            yield from self.iter_window(mid + timedelta(days=1), end, extra)
            return
        skip = 0
        while skip < min(total, MAX_SKIP):
            page = self._get({"search": search, "limit": self.page_size, "skip": skip,
                              "sort": "date_received:asc"})
            results = page.get("results", [])
            if not results:
                break
            yield from results
            skip += len(results)

    def iter_range(self, start: date, end: date, window_days: int = 31,
                   max_records: int | None = None) -> Iterator[dict]:
        n = 0
        cur = start
        while cur <= end:
            w_end = min(end, cur + timedelta(days=window_days - 1))
            for rec in self.iter_window(cur, w_end):
                yield rec
                n += 1
                if max_records and n >= max_records:
                    return
            cur = w_end + timedelta(days=1)
