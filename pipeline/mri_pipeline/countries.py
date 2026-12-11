"""Country code normalisation to ISO 3166-1 alpha-2.

FDA MAUDE `reporter_country_code` is mostly FIPS 10-4 (JA=Japan, GM=Germany, UK, SP, AS=Australia,
CH=China, SZ=Switzerland, ...) but a few reports use ISO (GB, DE, KR, CN, IE, IL).
Rule (Thomas, 2026-12-09): FDA codes are read as FIPS; where a code is valid in both systems with
different meanings, the FIPS meaning wins, except where the ISO reading is clearly the plausible one
for an MRI report (GB, ES, SG, CN, KR, SE, ZA, IL, DE, IE). Other sources already deliver ISO.
"""
from __future__ import annotations

# FIPS 10-4 codes that differ from ISO (only the ones that matter in practice + common ones)
FIPS_TO_ISO = {
    "JA": "JP", "GM": "DE", "UK": "GB", "CH": "CN", "SP": "ES", "AS": "AU", "AU": "AT", "SZ": "CH",
    "KS": "KR", "TU": "TR", "SW": "SE", "CI": "CL", "DA": "DK", "PO": "PT", "IS": "IL", "RS": "RU",
    "SF": "ZA", "EI": "IE", "EZ": "CZ", "SN": "SG", "TS": "TN", "TC": "AE", "EN": "EE", "VM": "VN",
    "RP": "PH", "LH": "LT", "KZ": "KZ", "KN": "KR", "WZ": "SZ", "UP": "UA", "LO": "SK", "LE": "LB",
    "MU": "OM", "MO": "MA", "IZ": "IQ", "BK": "BA", "NT": "CW", "LG": "LV", "KU": "KW", "GG": "GE",
    "CE": "LK", "BU": "BG", "BG": "BD", "AG": "DZ", "PM": "PA", "MP": "MU", "IC": "IS", "DR": "DO",
    "CS": "CR", "BO": "BY", "AE": "AE", "TW": "TW", "HK": "HK", "MX": "MX", "ID": "ID",
    "MY": "MY", "SA": "SA", "EG": "EG", "IR": "IR", "TH": "TH", "HU": "HU", "RO": "RO", "HR": "HR",
    "SI": "SI", "MT": "MT", "LU": "LU", "CY": "CY", "AM": "AM", "GP": "GP", "EC": "EC", "UY": "UY",
    "QA": "QA", "PR": "PR", "PK": "PK", "KE": "KE", "NC": "NC", "MZ": "MZ", "ET": "ET", "RE": "RE",
    "GH": "GH", "VE": "VE", "PE": "PE", "AR": "AR", "BR": "BR", "CA": "CA", "FR": "FR", "IT": "IT",
    "NL": "NL", "BE": "BE", "IN": "IN", "CO": "CO", "PL": "PL", "FI": "FI", "NZ": "NZ", "GR": "GR",
    "NO": "NO", "US": "US", "HQ": "UM", "SX": "SX",
}
# Codes that MAUDE uses in their ISO meaning (FIPS meaning implausible or nonexistent)
ISO_IN_MAUDE = {"GB", "ES", "SG", "CN", "KR", "SE", "ZA", "IL", "DE", "IE"}


def to_iso(code: str | None, database_name: str | None = "") -> str | None:
    """Return the ISO alpha-2 code, or the input unchanged if empty/unknown."""
    if not code:
        return code
    c = code.strip().upper()
    if not (database_name or "").startswith("FDA MAUDE"):
        return c
    if c in ISO_IN_MAUDE:
        return c
    return FIPS_TO_ISO.get(c, c)
