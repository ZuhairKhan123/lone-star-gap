"""
Pulls ZIP-level (ZCTA) population for specific ancestry/origin ACS
variables -- used as a demand-side weighting factor for
ethnicity/culturally-specific business searches, and summed across
multiple groups for affinity cases (e.g. cricket -> South Asian +
Caribbean ancestry population).

Reuses the same state-filter-with-national-fallback pattern as
fetch_zcta_demographics.py, and resolves variable codes at request time
via census_variable_lookup.py rather than hardcoded numbers.

Performance notes (added after a real-world report of ~5 minute search
times):
- Results are cached in-memory per (table, variable_code, year) for the
  life of the server process. A repeated search, or a different
  ethnicity search that happens to share a component (e.g. two searches
  both involving "Asian Indian"), reuses the cached fetch instead of
  re-hitting Census.
- Components are fetched IN PARALLEL (ThreadPoolExecutor) rather than
  one at a time -- the Census API has no documented single-request-at-a-
  time policy the way Nominatim/Overpass do, so this is safe. For a
  4-component affinity query (e.g. cricket), this turns ~4 sequential
  round trips into ~1.
- If the state-filtered query fails and this falls back to pulling ALL
  national ZCTAs (a much larger, slower payload), a warning is printed
  so this is visible instead of silently eating minutes of latency.
"""

import warnings
from concurrent.futures import ThreadPoolExecutor, as_completed

import config
from data_pipeline.census_http import get_json
from data_pipeline.census_variable_lookup import resolve_variable_code
from data_pipeline.fetch_zcta_demographics import _is_texas_zip, _extract_zcta_code

CENSUS_API_KEY = config.CENSUS_API_KEY

_variable_cache: dict = {}


def _add_key(url: str) -> str:
    if CENSUS_API_KEY:
        return f"{url}&key={CENSUS_API_KEY}"
    return url


def _fetch_single_variable(table: str, variable_code: str, year: int = 2023) -> dict:
    """Returns {zip: {"value": int, "moe": int}} for one ACS variable,
    TX ZCTAs only. Cached per (table, variable_code, year) for the
    process lifetime. Fetches the companion margin-of-error variable
    (same code with E->M suffix) alongside the estimate -- detailed
    ancestry/origin breakdowns at ZIP level can have large margins of
    error relative to the estimate itself, and presenting a point
    estimate with no uncertainty band overstates how precise the number
    really is."""
    cache_key = (table, variable_code, year)
    if cache_key in _variable_cache:
        return _variable_cache[cache_key]

    moe_code = variable_code[:-1] + "M" if variable_code.endswith("E") else variable_code + "M"

    # See fetch_zcta_demographics.py for the full explanation: the
    # for/in state filter doesn't reliably work for ZCTA geography --
    # Census's documented method for "all ZCTAs within a state" is the
    # ucgid predicate. Tried first; falls back to the old (broken, but
    # harmless to try) for/in form, then a true national pull as a last
    # resort, matching the same defensive chain used there.
    url = (
        f"https://api.census.gov/data/{year}/acs/acs5"
        f"?get=NAME,{variable_code},{moe_code}"
        f"&ucgid=pseudo(0400000US48$8600000)"
    )
    try:
        rows = get_json(_add_key(url))
    except RuntimeError:
        try:
            url = (
                f"https://api.census.gov/data/{year}/acs/acs5"
                f"?get=NAME,{variable_code},{moe_code}"
                f"&for=zip%20code%20tabulation%20area:*&in=state:48"
            )
            rows = get_json(_add_key(url))
        except RuntimeError:
            warnings.warn(
                f"[fetch_zcta_ancestry] Both the ucgid predicate and the in=state filter failed "
                f"for {table}/{variable_code} -- falling back to a national ZCTA pull (all "
                f"~33,000 US ZIP areas, filtered down to TX client-side). This is much slower."
            )
            url = (
                f"https://api.census.gov/data/{year}/acs/acs5"
                f"?get=NAME,{variable_code},{moe_code}"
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
            value = int(rec.get(variable_code)) if rec.get(variable_code) is not None else 0
        except (TypeError, ValueError):
            value = 0
        try:
            moe = int(rec.get(moe_code)) if rec.get(moe_code) is not None else None
        except (TypeError, ValueError):
            moe = None
        results[zcta] = {"value": value, "moe": moe}

    _variable_cache[cache_key] = results
    return results


def fetch_zcta_ancestry_population(components: list, year: int = 2023) -> dict:
    """
    components: list of {"table": "B02015", "label": "Chinese"} dicts
    (from ethnicity_groups.get_ancestry_components). Population is
    summed across all components per ZIP -- this is how the cricket
    affinity case combines multiple ancestry groups into one demand
    signal.

    Fetches each component in parallel (see module docstring). Returns
    {zip: {"value": summed_population, "moe": combined_moe}}. The MOE is
    combined via the Census Bureau's documented method for a sum of
    estimates -- sqrt(sum of each component's MOE squared) -- not a
    simple sum, which would overstate the combined uncertainty. Raises
    RuntimeError if any component's variable can't be resolved or
    fetched (fails loudly, doesn't silently drop a component and
    understate the population).
    """
    def _fetch_component(comp):
        variable_code = resolve_variable_code(comp["table"], comp["label"], year)
        return _fetch_single_variable(comp["table"], variable_code, year)

    totals: dict = {}
    moe_sq_sums: dict = {}
    with ThreadPoolExecutor(max_workers=min(len(components), 6)) as executor:
        futures = {executor.submit(_fetch_component, comp): comp for comp in components}
        for future in as_completed(futures):
            comp = futures[future]
            try:
                pop_by_zip = future.result()
            except Exception as e:
                raise RuntimeError(f"Failed fetching ancestry component {comp}: {e}")
            for z, info in pop_by_zip.items():
                totals[z] = totals.get(z, 0) + info["value"]
                if info["moe"] is not None:
                    moe_sq_sums[z] = moe_sq_sums.get(z, 0) + info["moe"] ** 2

    return {
        z: {"value": totals[z], "moe": round(moe_sq_sums[z] ** 0.5) if z in moe_sq_sums else None}
        for z in totals
    }
