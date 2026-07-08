"""
Pulls ZIP Code Tabulation Area (ZCTA) level demographics for Texas from
the ACS 5-Year API. ZCTAs approximate USPS ZIP codes closely enough for
this purpose (they're the Census Bureau's official ZIP-shaped geography).

Requires CENSUS_API_KEY (see fetch_census.py for signup link).
"""

import sys
import warnings
from pathlib import Path
from concurrent.futures import ThreadPoolExecutor
sys.path.insert(0, str(Path(__file__).parent.parent))
import config
from data_pipeline.census_http import get_json

CENSUS_API_KEY = config.CENSUS_API_KEY

# Texas ZCTA5s fall in these ranges. Used to filter national ZCTA pulls
# down to Texas only, since ZCTA doesn't nest cleanly under state in
# every ACS vintage's API.
TX_ZIP_RANGES = [(75000, 79999), (73301, 73301), (73344, 73344), (88510, 88595)]

_demographics_cache: dict = {}


def _is_texas_zip(zcta: str) -> bool:
    try:
        z = int(zcta)
    except (TypeError, ValueError):
        return False
    return any(lo <= z <= hi for lo, hi in TX_ZIP_RANGES)


def _add_key(url: str) -> str:
    if CENSUS_API_KEY:
        return f"{url}&key={CENSUS_API_KEY}"
    return url


def _extract_zcta_code(rec: dict):
    """
    Extracts the 5-digit ZCTA code from a Census API response row,
    handling multiple possible column shapes since the ucgid predicate
    and the legacy for/in predicate return different geography columns
    (this couldn't be verified against a live response from the
    development sandbox -- this defensive multi-path extraction is the
    safety net for that uncertainty).
    """
    # Legacy for/in shape
    if rec.get("zip code tabulation area"):
        return rec["zip code tabulation area"]
    # ucgid shape typically includes a GEO_ID or ucgid column formatted
    # like "8600000US75001" -- the last 5 characters are the ZCTA code.
    for key in ("GEO_ID", "ucgid"):
        val = rec.get(key)
        if val and len(val) >= 5 and val[-5:].isdigit():
            return val[-5:]
    return None


def fetch_zcta_demographics(year: int = 2023):
    """
    Returns list of dicts: zip, population, median_household_income,
    median_age -- filtered to Texas ZCTAs only.

    Cached per year for the server process's lifetime. This matters more
    than it might look: fetch_zcta_growth_proxy() below calls this same
    function for the current year internally, and without this cache
    that meant the 2023 ZCTA pull was happening TWICE per search (once
    directly, once inside the growth proxy) -- a real, avoidable
    duplicate fetch found while investigating slow search times.
    """
    if year in _demographics_cache:
        return _demographics_cache[year]

    # Primary method: Census's `ucgid` predicate, which is the
    # DOCUMENTED, supported way to request "all ZCTAs within a state"
    # (see Census Data API User Guide, "Ucgid_Predicate" page -- their
    # own example is literally "all ZIP Code Tabulation Areas fully/
    # partially within Maryland"). The standard `&for=...&in=state:XX`
    # predicate pattern does NOT reliably support ZCTA-by-state
    # filtering -- that was silently forcing a fallback to pulling all
    # ~33,000 US ZCTAs on every single request, which is almost
    # certainly why searches were taking minutes. 0400000US48 is the
    # GEOID for Texas (state FIPS 48); $8600000 is the ZCTA5 summary
    # level component of a "collection of geographies" ucgid query.
    url = (
        f"https://api.census.gov/data/{year}/acs/acs5"
        f"?get=NAME,B01003_001E,B01003_001M,B19013_001E,B19013_001M,B01002_001E"
        f"&ucgid=pseudo(0400000US48$8600000)"
    )
    try:
        rows = get_json(_add_key(url))
    except RuntimeError:
        # Fall back to the old for/in form, then to a full national pull,
        # in case ucgid isn't supported for this particular year/dataset
        # (its availability varies by dataset -- see Census docs). Kept
        # as a safety net, not the expected path.
        try:
            url = (
                f"https://api.census.gov/data/{year}/acs/acs5"
                f"?get=NAME,B01003_001E,B01003_001M,B19013_001E,B19013_001M,B01002_001E"
                f"&for=zip%20code%20tabulation%20area:*&in=state:48"
            )
            rows = get_json(_add_key(url))
        except RuntimeError:
            warnings.warn(
                f"[fetch_zcta_demographics] Both the ucgid predicate and the in=state filter "
                f"failed for year {year} -- falling back to a national ZCTA pull (all ~33,000 "
                f"US ZIP areas, filtered down to TX client-side). This is much slower. If you "
                f"see this warning, something has changed on Census's side for this vintage."
            )
            url = (
                f"https://api.census.gov/data/{year}/acs/acs5"
                f"?get=NAME,B01003_001E,B01003_001M,B19013_001E,B19013_001M,B01002_001E"
                f"&for=zip%20code%20tabulation%20area:*"
            )
            rows = get_json(_add_key(url))

    header, data_rows = rows[0], rows[1:]

    results = []
    for row in data_rows:
        rec = dict(zip(header, row))
        zcta = _extract_zcta_code(rec)
        if not _is_texas_zip(zcta):
            continue
        results.append({
            "zip": zcta,
            "population": _safe_int(rec.get("B01003_001E")),
            "population_moe": _safe_int(rec.get("B01003_001M")),
            "median_household_income": _safe_int(rec.get("B19013_001E")),
            "median_household_income_moe": _safe_int(rec.get("B19013_001M")),
            "median_age": _safe_float(rec.get("B01002_001E")),
        })

    _demographics_cache[year] = results
    return results


def fetch_zcta_growth_proxy(recent_year: int = 2023, older_year: int = 2019):
    """
    No PEP data exists at ZCTA level, so this approximates growth by
    comparing ACS 5-year population estimates from two different vintages.
    Labeled clearly as a proxy, not a precise annual growth rate.

    Fetches both years in parallel -- they're independent requests, and
    fetch_zcta_demographics()'s own cache means this is now free if the
    recent_year data was already pulled elsewhere in the same process.
    """
    with ThreadPoolExecutor(max_workers=2) as executor:
        recent_future = executor.submit(fetch_zcta_demographics, recent_year)
        older_future = executor.submit(fetch_zcta_demographics, older_year)
        recent = {r["zip"]: r["population"] for r in recent_future.result()}
        older = {r["zip"]: r["population"] for r in older_future.result()}

    growth = {}
    for z, pop_recent in recent.items():
        pop_older = older.get(z)
        if pop_older and pop_older > 0 and pop_recent is not None:
            growth[z] = (pop_recent - pop_older) / pop_older
        else:
            growth[z] = None
    return growth


def _safe_int(val):
    try:
        return int(val)
    except (TypeError, ValueError):
        return None


def _safe_float(val):
    try:
        return float(val)
    except (TypeError, ValueError):
        return None


if __name__ == "__main__":
    demo = fetch_zcta_demographics()
    print(f"Pulled {len(demo)} TX ZIP codes")
    print(demo[:3])
