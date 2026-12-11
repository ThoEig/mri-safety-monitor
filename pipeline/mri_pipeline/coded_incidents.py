"""Coded-only incident databases -> shared `incidents` table (added 2026-12-09).

Two national incident databases publish individual reports in bulk, but only as coded fields:
no narrative text. Thomas (2026-12-09) chose to store their MRI-scanner reports anyway, as
coded data: LLM fields are "n/a" (nothing for the LLM to read), mri_incident = "Yes" because the
report is filed against an MRI system.

* Brazil ANVISA tecnovigilancia (Notivisa open data), one CSV, refreshed often:
  https://dados.anvisa.gov.br/dados/DADOS_ABERTOS_TECNOVIGILANCIA.csv  (Latin-1, ';')
  Kept: technical product name = "EQUIPAMENTO DE IMAGEM POR RESSONANCIA MAGNETICA (IRM)".
  No manufacturer, no brand, no free text. ID ANVISA-<NU_NOTIFICACAO>.
* Health Canada Medical Device Incidents (MDI), full extract zip, refreshed ~quarterly:
  https://hpr-rps.hres.ca/files/extract.zip  (pipe-separated tables)
  Kept: incidents with a device whose preferred-name code is an MR system/coil/magnet
  (90LNH, 90MOS, 90VIM, 90WRT). Has manufacturer, trade name, severity; no narrative.
  ID HC-MDI-<INCIDENT_ID>.

Both files are full snapshots: every run re-reads them and inserts only new IDs (insert-only).

Usage:
  python -m mri_pipeline.coded_incidents                 # both sources (Turso via env vars)
  python -m mri_pipeline.coded_incidents --only anvisa --dry-run --dump rows.json
"""
from __future__ import annotations

import argparse
import csv
import io
import json
import re
import unicodedata
import zipfile

import requests

from . import db

ANVISA_URL = "https://dados.anvisa.gov.br/dados/DADOS_ABERTOS_TECNOVIGILANCIA.csv"
ANVISA_LINK = "https://dados.gov.br/dataset/tecnovigilancia-em-pos-mercado"
ANVISA_DB = "Brazil ANVISA Tecnovigilancia (Notivisa open data)"
HC_URL = "https://hpr-rps.hres.ca/files/extract.zip"
HC_LINK = "https://hpr-rps.hres.ca/mdi_landing.php"
HC_DB = "Health Canada Medical Device Incidents (MDI)"
HC_MR_CODES = {"90LNH", "90MOS", "90VIM", "90WRT"}
HC_COUNTRY = {"Canada": "CA", "United States of America": "US", "Germany": "DE", "Japan": "JP",
              "France": "FR", "United Kingdom": "GB", "Netherlands": "NL", "Switzerland": "CH"}
NA = "n/a"
CODED_NOTE = "n/a (coded source data, no text)"


def _plain(s: str) -> str:
    return unicodedata.normalize("NFKD", s or "").encode("ascii", "ignore").decode().upper()


def _get(url: str) -> bytes:
    r = requests.get(url, timeout=600)
    r.raise_for_status()
    return r.content


def _base_row() -> dict:
    NS = db.NOT_STATED
    row = {"mri_incident": "Yes", "device_code": NS,
           "involved_device": NS, "involved_device_source": NA,
           "involved_manufacturer": NS, "involved_manufacturer_source": NA,
           "patient_outcome": NS, "patient_outcome_source": NA}
    for c in db.LLM_ONLY:
        row[c] = NA
    row["llm_model"] = CODED_NOTE
    return row


def _text(title: str, rec: dict) -> str:
    lines = [title, "(Coded record: the source publishes no narrative text.)"]
    lines += [f"{k}: {v}" for k, v in rec.items() if v not in (None, "")]
    return "\n".join(lines)


# ---------------------------------------------------------------- Brazil
def anvisa_rows(raw: bytes) -> list[dict]:
    rows = []
    for r in csv.DictReader(io.StringIO(raw.decode("latin-1")), delimiter=";"):
        if "RESSONANCIA MAGNETICA" not in _plain(r.get("NOME_TECNICO_PRODUTO")):
            continue
        rec = {k: (v or "").strip() for k, v in r.items() if isinstance(v, str)}
        m = re.match(r"(\d\d)/(\d\d)/(\d{4})", rec.get("DATA_NOTIFICACAO", ""))
        date = f"{m.group(3)}-{m.group(2)}-{m.group(1)}" if m else None
        ev = rec.get("CODIFICACAO_EVENTO_ADVERSO", "")
        etype = rec.get("TIPO_NOTIFICACAO", "") + (f": {ev}" if ev else "")
        sub = rec.get("SUBTIPO_QUEIXA")
        if sub:
            etype += f" ({sub})"
        row = _base_row()
        row.update({
            "incident_id": f"ANVISA-{rec['NU_NOTIFICACAO']}",
            "database_name": ANVISA_DB,
            "database_identifier": rec["NU_NOTIFICACAO"],
            "record_type": "Incident Report",
            "report_link": ANVISA_LINK,
            "incident_date": date or db.NOT_STATED,
            "incident_date_source": "Report date" if date else NA,
            "date_reported": date or db.NOT_STATED,
            "country": "BR", "country_source": "Original",
            "reported_event_type": etype or db.NOT_STATED,
            "reported_device": rec.get("NOME_TECNICO_PRODUTO") or db.NOT_STATED,
            "reported_manufacturer": db.NOT_STATED,
            "original_text": _text("ANVISA Notivisa tecnovigilancia notification (open data CSV)", rec),
        })
        if "OBITO" in _plain(ev):
            row["patient_outcome"], row["patient_outcome_source"] = "Fatal", "Original"
        rows.append(row)
    return rows


# ---------------------------------------------------------------- Canada
def _tables(raw: bytes) -> dict[str, list[dict]]:
    out = {}
    with zipfile.ZipFile(io.BytesIO(raw)) as z:
        for name in z.namelist():
            base = name.rsplit("/", 1)[-1]
            if base.endswith(".dsv"):
                txt = z.read(name).decode("utf-8-sig")
                out[base[:-4]] = list(csv.DictReader(io.StringIO(txt), delimiter="|"))
    return out


def hc_rows(raw: bytes) -> list[dict]:
    t = _tables(raw)
    pref = {r["PREF_NAME_CODE"]: r["PREF_DESC_E"] for r in t["PREF_NAME_CODE_TABLE"]}
    pdc = {r["PATIENT_DEV_CD"]: r["DESC_E"] for r in t["PATIENT_DEVICE_CODE_TABLE"]}
    devs, comps, codes = {}, {}, {}
    for r in t["INCIDENT_DEVICE"]:
        devs.setdefault(r["INCIDENT_ID"], []).append(r)
    keep = {i for i, ds in devs.items() if any(d["PREF_NAME_CODE"] in HC_MR_CODES for d in ds)}
    for r in t["INCIDENT_COMPANY"]:
        if r["INCIDENT_ID"] in keep:
            comps.setdefault(r["INCIDENT_ID"], []).append(r)
    for r in t["INCIDENT_PATIENT_DEVICE_CODE"]:
        if r["INCIDENT_ID"] in keep:
            codes.setdefault(r["INCIDENT_ID"], []).append(pdc.get(r["PATIENT_DEV_CD"], r["PATIENT_DEV_CD"]))
    rows = []
    for inc in t["INCIDENT"]:
        iid = inc["INCIDENT_ID"]
        if iid not in keep:
            continue
        ds, cs = devs[iid], comps.get(iid, [])
        mr = [d for d in ds if d["PREF_NAME_CODE"] in HC_MR_CODES]
        makers = [c["COMPANY_NAME"] for c in cs if "MANUFACTURER" in c["ROLE_E"].upper()]
        rec = {"Incident type": inc["INCIDENT_TYPE_E"], "Received": inc["RECEIPT_DT"],
               "Incident date": inc["INCIDENT_DT"], "Aware date": inc["INC_AWARE_DT"],
               "Source country": inc["SOURCE_OF_RECALL_E"], "Hazard severity": inc["HAZARD_SEVERITY_CODE_E"]}
        for d in ds:
            rec[f"Device {d['DEVICE_ID']}"] = (f"{d['TRADE_NAME']} | {d['PREF_NAME_CODE']} "
                                               f"{pref.get(d['PREF_NAME_CODE'], '')} | class {d['RISK_CLASSIFICATION']}"
                                               f" | {d['USAGE_CODE_TERM_E']}")
        for c in cs:
            rec[f"Company {c['COMPANY_ID']}"] = f"{c['COMPANY_NAME']} {c['ROLE_E']}"
        if codes.get(iid):
            rec["Problem / health effect codes"] = "; ".join(sorted(set(codes[iid])))
        inc_dt, rec_dt = inc["INCIDENT_DT"] or None, inc["RECEIPT_DT"] or None
        country = HC_COUNTRY.get(inc["SOURCE_OF_RECALL_E"])
        row = _base_row()
        row.update({
            "incident_id": f"HC-MDI-{iid}",
            "database_name": HC_DB,
            "database_identifier": iid,
            "record_type": "Incident Report",
            "report_link": HC_LINK,
            "incident_date": inc_dt or rec_dt or db.NOT_STATED,
            "incident_date_source": "Original" if inc_dt else ("Report date" if rec_dt else NA),
            "date_reported": rec_dt or db.NOT_STATED,
            "country": country or db.NOT_STATED, "country_source": "Original" if country else NA,
            "reported_event_type": inc["HAZARD_SEVERITY_CODE_E"] or inc["INCIDENT_TYPE_E"] or db.NOT_STATED,
            "reported_device": "; ".join(sorted({d["TRADE_NAME"] for d in mr})) or db.NOT_STATED,
            "reported_manufacturer": "; ".join(sorted(set(makers))) or db.NOT_STATED,
            "device_code": "; ".join(sorted({d["PREF_NAME_CODE"] for d in mr})),
            "original_text": _text("Health Canada MDI incident (full extract, coded tables)", rec),
        })
        if "DEATH" in inc["HAZARD_SEVERITY_CODE_E"].upper() and "POTENTIAL" not in inc["HAZARD_SEVERITY_CODE_E"].upper():
            row["patient_outcome"], row["patient_outcome_source"] = "Fatal", "Original"
        rows.append(row)
    return rows


SOURCES = {"anvisa": (ANVISA_URL, ANVISA_DB, anvisa_rows), "hc": (HC_URL, HC_DB, hc_rows)}


def run(store=None, dry_run=False, only=None, log=print) -> dict:
    stats, allrows = {}, []
    for key, (url, dbname, fn) in SOURCES.items():
        if only and key != only:
            continue
        rows = fn(_get(url))
        existing = set()
        if store:
            existing = {r["incident_id"] for r in store.query(
                "SELECT incident_id FROM incidents WHERE database_name=?", (dbname,))}
        new = [r for r in rows if r["incident_id"] not in existing]
        if store and not dry_run and new:
            store.execute_many([db.insert_sql(r) for r in new])
        stats[key] = {"mri_rows": len(rows), "new": len(new)}
        log(f"{dbname}: {len(rows)} MRI rows, {len(new)} new", flush=True)
        allrows += rows
    stats["rows"] = allrows
    return stats


def main(argv=None):
    ap = argparse.ArgumentParser()
    ap.add_argument("--local")
    ap.add_argument("--dry-run", action="store_true")
    ap.add_argument("--only", choices=list(SOURCES))
    ap.add_argument("--dump")
    a = ap.parse_args(argv)
    store = None
    if not a.dry_run or a.local:
        from .store import connect
        store = connect(a.local)
    st = run(store, a.dry_run, a.only)
    if a.dump:
        json.dump(st["rows"], open(a.dump, "w"), indent=1, ensure_ascii=False)
    print(json.dumps({k: v for k, v in st.items() if k != "rows"}))


if __name__ == "__main__":
    main()
