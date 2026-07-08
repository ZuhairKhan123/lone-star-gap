"""
Pulls ZIP-level (ZCTA) housing tenure (% renter-occupied) and structure
type (% multi-family) from ACS 5-Year tables B25003 (Tenure) and B25024
(Units in Structure).

Why this exists: comparing this app's output against an external LLM's
analysis of the same business categories surfaced a real, specific gap.
For businesses like laundromats, renter percentage and multi-family
housing density are the actual primary demand drivers -- not population,
income, or growth, which is all this app had before. A renter-heavy
apartment corridor with modest income can be a far better laundromat
site than a wealthy, fast-growing suburb of owner-occupied single-family
homes with in-unit washers/dryers. This fetcher closes that gap with
real ACS data, using the same request-time variable-label resolution as
the ancestry pipeline (census_variable_lookup.py) rather than hardcoded
numeric codes.
"""

import config
from data_pipeline.census_http import get_json
from data_pipeline.census_variable_lookup import resolve_variable_code
from data_pipeline.fetch_zcta_demographics import _is_texas_zip, _extract_zcta_code

CENSUS_API_KEY = config.CENSUS_API_KEY

_housing_cache: dict = {}


def _add_key(url: str) -> str:
    if CENSUS_API_KEY:
        return f"{url}&key={CENSUS_API_KEY}"
    return url


def _fetch_variable_pair(table: str, numerator_label: str, denominator_label: str, year: int = 2023):
    """Returns {zip: (numerator, denominator)} for a table where we need
    two related variables (e.g. renter-occupied / total occupied)."""
    numerator_code = resolve_variable_code(table, numerator_label, year)
    denominator_code = resolve_variable_code(table, denominator_label, year)

    url = (
        f"https://api.census.gov/data/{year}/acs/acs5"
        f"?get=NAME,{numerator_code},{denominator_code}"
        f"&ucgid=pseudo(0400000US48$8600000)"
    )
    try:
        rows = get_json(_add_key(url))
    except RuntimeError:
        url = (
            f"https://api.census.gov/data/{year}/acs/acs5"
            f"?get=NAME,{numerator_code},{denominator_code}"
            f"&for=zip%20code%20tabulation%20area:*&in=state:48"
        )
        try:
            rows = get_json(_add_key(url))
        except RuntimeError:
            url = (
                f"https://api.census.gov/data/{year}/acs/acs5"
                f"?get=NAME,{numerator_code},{denominator_code}"
                f"&for=zip%20code%20tabulation%20area:*"
            )
            rows = get_json(_add_key(url))

    header, data_rows = rows[0], rows[1:]
    results = {}
    for row in data_rows:
        rec = dict(zip(header, row))
        zcta = _extract_zcta_code(rec)
        if not zcta or not _is_texas_zip(zcta):
            continue
        try:
            num = int(rec.get(numerator_code)) if rec.get(numerator_code) is not None else None
            denom = int(rec.get(denominator_code)) if rec.get(denominator_code) is not None else None
        except (TypeError, ValueError):
            num, denom = None, None
        results[zcta] = (num, denom)
    return results


def fetch_renter_percentage(year: int = 2023) -> dict:
    """Returns {zip: renter_occupied_pct} (0-100), from ACS table B25003 (Tenure)."""
    cache_key = ("renter_pct", year)
    if cache_key in _housing_cache:
        return _housing_cache[cache_key]

    pairs = _fetch_variable_pair("B25003", "Renter occupied", "Total", year)
    result = {}
    for zcta, (renter, total) in pairs.items():
        if total and renter is not None:
            result[zcta] = round(100 * renter / total, 2)
    _housing_cache[cache_key] = result
    return result


def fetch_multifamily_percentage(year: int = 2023) -> dict:
    """
    Returns {zip: multifamily_pct} (0-100) -- % of housing units in
    structures with 2+ units, from ACS table B25024 (Units in Structure).
    Computed as 100 - (single-family detached + attached) / total, since
    that's more robust to label-text variation across vintages than
    summing every multi-unit category individually.
    """
    cache_key = ("multifamily_pct", year)
    if cache_key in _housing_cache:
        return _housing_cache[cache_key]

    detached = _fetch_variable_pair("B25024", "1, detached", "Total", year)
    attached = _fetch_variable_pair("B25024", "1, attached", "Total", year)

    result = {}
    for zcta, (det_units, total) in detached.items():
        att_units = attached.get(zcta, (0, total))[0] or 0
        if total and det_units is not None:
            single_family = det_units + att_units
            result[zcta] = round(100 * (1 - single_family / total), 2)
    _housing_cache[cache_key] = result
    return result
