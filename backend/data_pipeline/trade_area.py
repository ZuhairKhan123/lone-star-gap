"""
"Trade area" context for the final top-N results.

Honest scope note: a real trade-area analysis draws a drive-time
polygon or radius buffer around a specific site and pulls demographics
for everything inside it. That requires either a live routing API (not
available/testable in this build) or geocoding every one of Texas's
~1,800 ZCTAs per request (too slow for a live search). This module is a
narrower, defensible middle ground: it geocodes the already-ranked
candidate pool (which the app computes anyway for scoring) and reports,
for each final top-N result, which OTHER ranked candidates are within a
given radius -- real straight-line distance, real Census data, but only
covering the candidate pool already in play, not a full sweep of every
surrounding ZIP. Labeled as such in the API response and UI; do not
present this as a complete trade-area analysis.
"""

import math
from concurrent.futures import ThreadPoolExecutor, as_completed

from data_pipeline.geocode import geocode_zip


def _haversine_miles(lat1, lon1, lat2, lon2):
    R = 3958.8  # Earth radius in miles
    phi1, phi2 = math.radians(lat1), math.radians(lat2)
    dphi = math.radians(lat2 - lat1)
    dlambda = math.radians(lon2 - lon1)
    a = math.sin(dphi / 2) ** 2 + math.cos(phi1) * math.cos(phi2) * math.sin(dlambda / 2) ** 2
    return 2 * R * math.asin(min(1, math.sqrt(a)))


def geocode_pool(zip_codes: list, max_workers: int = 8) -> dict:
    """Geocodes a list of ZIPs in parallel. Zippopotam (the primary
    provider in geocode.py) has no documented rate limit, so parallelizing
    is reasonable here -- unlike the Nominatim fallback path, which
    still self-throttles internally if it's ever reached. Returns
    {zip: (lat, lon)}; ZIPs that fail to geocode are simply omitted, not
    raised as an error -- one bad ZIP shouldn't break trade-area context
    for the rest of the pool."""
    coords = {}
    with ThreadPoolExecutor(max_workers=max_workers) as executor:
        futures = {executor.submit(geocode_zip, z): z for z in zip_codes}
        for future in as_completed(futures):
            z = futures[future]
            try:
                coords[z] = future.result()
            except RuntimeError:
                continue
    return coords


def compute_trade_area_context(top_results: list, candidate_pool: list, radius_miles: float = 10.0):
    """
    top_results: the final top-N scored ZIP dicts being returned to the user.
    candidate_pool: a wider set of scored ZIP dicts (e.g. top ~30 by
    Census ranking) to search for nearby context within.
    radius_miles: how far counts as "nearby" for this context layer.

    Mutates nothing; returns {zip: {"radius_miles":.., "nearby_candidates": [...] , "combined_population": int}}
    for each ZIP in top_results. Geocoding failures degrade gracefully:
    a ZIP that can't be geocoded gets an explicit "unavailable" note
    instead of silently showing zero nearby candidates (which would look
    like "confirmed no nearby competition" rather than "couldn't check").
    """
    all_zips = list({r["zip"] for r in top_results} | {c["zip"] for c in candidate_pool})
    coords = geocode_pool(all_zips)

    pool_by_zip = {c["zip"]: c for c in candidate_pool}

    context = {}
    for r in top_results:
        z = r["zip"]
        if z not in coords:
            context[z] = {"available": False, "reason": "Could not geocode this ZIP for trade-area context."}
            continue

        lat, lon = coords[z]
        nearby = []
        for c in candidate_pool:
            if c["zip"] == z or c["zip"] not in coords:
                continue
            dist = _haversine_miles(lat, lon, *coords[c["zip"]])
            if dist <= radius_miles:
                nearby.append({
                    "zip": c["zip"],
                    "distance_miles": round(dist, 1),
                    "population": c.get("population"),
                    "opportunity_score": c.get("opportunity_score"),
                })
        nearby.sort(key=lambda n: n["distance_miles"])

        context[z] = {
            "available": True,
            "radius_miles": radius_miles,
            "nearby_ranked_candidates": nearby,
            "combined_population_in_radius": (r.get("population") or 0) + sum(n["population"] or 0 for n in nearby),
        }

    return context


def select_geographically_diverse(scored_pool: list, coords_by_zip: dict, n: int, min_distance_miles: float = 20.0):
    """
    Greedily selects up to n results from scored_pool (already sorted by
    score descending), skipping any candidate within min_distance_miles
    of an already-selected result.

    This is a genuinely different mechanism from demand-side weighting
    (ancestry, housing, etc.): those change WHICH ZIP scores highest;
    this changes WHICH of the top-scoring candidates actually gets
    shown. It directly targets a real symptom found in practice --
    generic searches naturally cluster around the same few statewide
    boomtowns (population/growth/income correlate across almost every
    category), and ancestry-weighted searches are if anything MORE
    exposed to this, since TX ancestry populations are themselves often
    concentrated in just one or two metro pockets.

    If the pool is too geographically clustered to find n diverse picks
    (e.g. a very niche category with real demand in only one metro),
    backfills remaining slots with the next-highest-scoring excluded
    candidates rather than silently returning fewer than n results --
    each backfilled entry is flagged with diversity_backfill=True so
    the relaxation is visible, not hidden.
    """
    selected = []
    excluded = []
    for candidate in scored_pool:
        if len(selected) >= n:
            excluded.append(candidate)
            continue
        z = candidate["zip"]
        coords = coords_by_zip.get(z)
        if coords is None:
            candidate["diversity_backfill"] = False
            selected.append(candidate)
            continue
        too_close = False
        for s in selected:
            s_coords = coords_by_zip.get(s["zip"])
            if s_coords is not None and _haversine_miles(*coords, *s_coords) < min_distance_miles:
                too_close = True
                break
        if too_close:
            excluded.append(candidate)
        else:
            candidate["diversity_backfill"] = False
            selected.append(candidate)

    if len(selected) < n:
        for candidate in excluded:
            if len(selected) >= n:
                break
            candidate["diversity_backfill"] = True
            selected.append(candidate)

    return selected
