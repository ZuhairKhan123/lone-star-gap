"""
Pulls ZIP-level existing establishment counts for a given NAICS code from
the Census ZIP Code Business Patterns (ZBP) data, which the Census Bureau
has published as part of the CBP API since reference year 2019
(https://www.census.gov/data/developers/data-sets/cbp-zbp.html).

Important data-quality note: to protect individual business
confidentiality, the Census Bureau suppresses establishment counts for
small ZIP+NAICS combinations. A suppressed value is returned here as
`None` (unknown), NOT as 0 -- treat `establishments: None` as "data
withheld," not "no competitors." This matters a lot for a top-5 ranking:
a suppressed ZIP might actually have 1-2 establishments, just not
disclosed.
"""

import sys
from pathlib import Path
sys.path.insert(0, str(Path(__file__).parent.parent))
from concurrent.futures import ThreadPoolExecutor, as_completed
import config
from data_pipeline.census_http import get_json

CENSUS_API_KEY = config.CENSUS_API_KEY

_naics_cache: dict = {}


def _add_key(url: str) -> str:
    if CENSUS_API_KEY:
        return f"{url}&key={CENSUS_API_KEY}"
    return url


def fetch_zip_establishments_by_naics(naics_code: str, year: int = 2022):
    """
    Returns dict of {zip: {"establishments": int|None, "employment": int|None,
    "suppressed": bool}} for the given NAICS2017 code, nationwide (ZBP
    does not support a state filter server-side, so callers should
    intersect with a Texas ZIP list from fetch_zcta_demographics).

    This is a large nationwide payload -- cached per (naics_code, year)
    for the server process's lifetime so repeat searches of the same
    category don't re-fetch it.
    """
    cache_key = (naics_code, year)
    if cache_key in _naics_cache:
        return _naics_cache[cache_key]

    url = (
        f"https://api.census.gov/data/{year}/cbp"
        f"?get=NAME,ESTAB,EMP"
        f"&for=zip%20code:*"
        f"&NAICS2017={naics_code}"
    )
    rows = get_json(_add_key(url))
    header, data_rows = rows[0], rows[1:]

    results = {}
    for row in data_rows:
        rec = dict(zip(header, row))
        zip_code = rec.get("zip code")
        estab_raw = rec.get("ESTAB")
        emp_raw = rec.get("EMP")
        suppressed = estab_raw in (None, "", "N", "S", "D")
        results[zip_code] = {
            "establishments": _safe_int(estab_raw) if not suppressed else None,
            "employment": _safe_int(emp_raw) if not suppressed else None,
            "suppressed": suppressed,
        }

    _naics_cache[cache_key] = results
    return results


def fetch_zip_establishments_by_naics_bundle(naics_codes: list, year: int = 2022):
    """
    Sums establishment/employment counts across multiple NAICS codes per
    ZIP -- used for categories where a single code structurally
    undercounts real competition (see business_search.COMPETITOR_NAICS_BUNDLES),
    e.g. cell phone stores (443142) missing carrier-operated stores
    classified under wireless carriers (517312).

    Suppression is OR'd across codes: if ANY code has a suppressed value
    for a ZIP, the summed total for that ZIP is marked suppressed too,
    since the true combined total can't be known precisely in that case.

    Fetches each code in the bundle in parallel -- the Census API has no
    documented single-request-at-a-time policy, so this is safe and
    turns e.g. a 2-code bundle's 2 sequential nationwide pulls into 1
    round trip's worth of wall-clock time.
    """
    if len(naics_codes) == 1:
        return fetch_zip_establishments_by_naics(naics_codes[0], year)

    per_code_results = {}
    with ThreadPoolExecutor(max_workers=min(len(naics_codes), 6)) as executor:
        futures = {executor.submit(fetch_zip_establishments_by_naics, code, year): code for code in naics_codes}
        for future in as_completed(futures):
            code = futures[future]
            per_code_results[code] = future.result()

    combined: dict = {}
    for code in naics_codes:
        per_zip = per_code_results[code]
        for zip_code, info in per_zip.items():
            if zip_code not in combined:
                combined[zip_code] = {"establishments": 0, "employment": 0, "suppressed": False}
            if info["suppressed"]:
                combined[zip_code]["suppressed"] = True
            else:
                combined[zip_code]["establishments"] += info["establishments"] or 0
                combined[zip_code]["employment"] += info["employment"] or 0
    return combined


def _safe_int(val):
    try:
        return int(val)
    except (TypeError, ValueError):
        return None


if __name__ == "__main__":
    demo = fetch_zip_establishments_by_naics("445110")  # grocery stores
    print(f"Pulled establishment counts for {len(demo)} ZIP codes nationwide")
