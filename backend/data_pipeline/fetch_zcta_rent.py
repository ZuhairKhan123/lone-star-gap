"""
Pulls ZIP-level median gross rent from ACS table B25064 -- used as a
real, honest cost-context signal, addressing a known gap flagged
earlier: Opportunity Score is demand / supply only, with no idea what
it costs to actually operate there. A top-ranked ZIP can still be
financially unworkable after real estate costs.

IMPORTANT SCOPE NOTE: this is RESIDENTIAL gross rent (what renters pay
for housing), not commercial/retail lease rates. There is no free,
reliable, API-accessible source of actual commercial rent-per-square-
foot by ZIP -- that data is proprietary (CoStar, LoopNet, etc.).
Residential rent is a real, defensible correlate of general area cost
(expensive residential areas tend to have expensive commercial space
too), but it is a proxy, not a direct measurement. Never present this
as commercial lease pricing.
"""

import config
from data_pipeline.census_http import get_json
from data_pipeline.fetch_zcta_demographics import _is_texas_zip, _extract_zcta_code

CENSUS_API_KEY = config.CENSUS_API_KEY

_rent_cache: dict = {}


def _add_key(url: str) -> str:
    if CENSUS_API_KEY:
        return f"{url}&key={CENSUS_API_KEY}"
    return url


def fetch_median_gross_rent(year: int = 2023) -> dict:
    """Returns {zip: {"value": int, "moe": int}} for ACS B25064 (median
    gross rent), TX ZCTAs only. Cached per year for the process lifetime."""
    if year in _rent_cache:
        return _rent_cache[year]

    url = (
        f"https://api.census.gov/data/{year}/acs/acs5"
        f"?get=NAME,B25064_001E,B25064_001M"
        f"&ucgid=pseudo(0400000US48$8600000)"
    )
    try:
        rows = get_json(_add_key(url))
    except RuntimeError:
        url = (
            f"https://api.census.gov/data/{year}/acs/acs5"
            f"?get=NAME,B25064_001E,B25064_001M"
            f"&for=zip%20code%20tabulation%20area:*&in=state:48"
        )
        try:
            rows = get_json(_add_key(url))
        except RuntimeError:
            url = (
                f"https://api.census.gov/data/{year}/acs/acs5"
                f"?get=NAME,B25064_001E,B25064_001M"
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
            value = int(rec.get("B25064_001E")) if rec.get("B25064_001E") is not None else None
        except (TypeError, ValueError):
            value = None
        try:
            moe = int(rec.get("B25064_001M")) if rec.get("B25064_001M") is not None else None
        except (TypeError, ValueError):
            moe = None
        results[zcta] = {"value": value, "moe": moe}

    _rent_cache[year] = results
    return results
