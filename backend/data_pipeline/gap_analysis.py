"""
Combines demographic data (demand side) with establishment counts
(supply side) into a per-ZIP Opportunity Score for a chosen business
category.

Methodology
-----------
1. Location Quotient (LQ):
     per_capita_local  = establishments_in_zip / population_in_zip
     per_capita_state   = sum(establishments) / sum(population)  [statewide]
     LQ = per_capita_local / per_capita_state
   LQ < 1 means the ZIP has FEWER of this business type per resident
   than the state average -- i.e. potentially under-served.

2. Demand Score (0-1, normalized across ZIPs, log-scale for population/
   ancestry counts to avoid a few statewide outlier ZIPs compressing
   every other ZIP's real differences toward 0):
     weighted blend of population, growth rate, median household income,
     and (when relevant) real ZIP-level ancestry/origin population or
     housing tenure data.

3. Opportunity Score = Demand Score / (LQ + epsilon)
   High demand + low existing supply -> high opportunity score.
   This is a heuristic starting point, not a guarantee -- always pair
   with local due diligence (rent costs, foot traffic, zoning, etc).
"""

import math

EPSILON = 0.05  # avoids division by zero / over-rewarding zero-establishment ZIPs


def compute_zip_opportunity_scores(
    demographics: list[dict],
    growth_by_zip: dict,
    establishments_by_zip: dict,
    weights: dict = None,
    is_essential: bool = False,
    ancestry_population_by_zip: dict = None,
    weight_ancestry: float = None,
    housing_signal_by_zip: dict = None,
    weight_housing: float = None,
):
    """
    Same methodology as compute_opportunity_scores, adapted for ZIP-level
    (ZCTA) records. Key difference: ZBP suppresses small establishment
    counts for disclosure control. A suppressed ZIP's true count is
    unknown but is very unlikely to be large (suppression triggers at low
    counts) -- rather than treating unknown as 0 (which would falsely
    make suppressed ZIPs look wide open) or dropping them (which would
    hide plausible opportunities), we impute the median observed
    (non-suppressed) establishment count across all ZIPs for this NAICS
    code, and flag `data_suppressed: true` so it's never presented as
    a confirmed number.

    ancestry_population_by_zip: optional {zip: {"value": int, "moe": int}} for a real
    ancestry/origin ACS variable (or summed across several, for affinity
    cases). When provided, it becomes a demand-score component -- this is
    what makes a "Korean restaurant" or "cricket academy" search actually
    weight toward ZIPs with the relevant population, not just generic
    total population/growth/income.

    housing_signal_by_zip: optional {zip: {"renter_pct":.., "multifamily_pct":..}}
    for categories where housing tenure/structure -- not population or
    income -- is the real demand driver (e.g. laundromats). Blended
    50/50 renter% + multifamily% into a single housing demand component.
    """
    weights = dict(weights or {"population": 0.4, "growth": 0.3, "income": 0.3})
    if ancestry_population_by_zip is not None:
        # Ancestry weight defaults MUCH higher than before (was 0.4, tied
        # with raw population). For a culturally-targeted business, raw
        # total population is a weak signal on its own -- what matters is
        # the population of the specific community, which the ancestry
        # component already captures. Tying them at equal weight let a
        # ZIP with a huge general population but a negligible target
        # community (real case found: population 82,792 but only 23
        # people of the relevant ancestry) outrank a ZIP with a real,
        # concentrated community (population 46,857 but 4,253 of the
        # relevant ancestry -- 9% of the population vs 0.03%). Default
        # bumped so ancestry dominates the blend by default; still fully
        # overridable via weight_ancestry.
        weights["ancestry"] = weight_ancestry if weight_ancestry is not None else 1.2
        # Renormalize so all components (including ancestry) sum to ~1,
        # rather than just piling an extra weighted term on top.
        total = sum(weights.values())
        if total > 0:
            weights = {k: v / total for k, v in weights.items()}

    if housing_signal_by_zip is not None:
        # Housing (renter %/multifamily %) dominates similarly to ancestry
        # for categories that genuinely depend on it -- population/income
        # are weak proxies for "does this ZIP have the renter-heavy,
        # multi-family housing stock this business actually needs."
        weights["housing"] = weight_housing if weight_housing is not None else 1.0
        total = sum(weights.values())
        if total > 0:
            weights = {k: v / total for k, v in weights.items()}

    observed_estabs = [
        v["establishments"] for v in establishments_by_zip.values()
        if v["establishments"] is not None
    ]
    median_estab = sorted(observed_estabs)[len(observed_estabs) // 2] if observed_estabs else 0

    merged = []
    estab_lookup_matches = 0
    for z in demographics:
        zip_code = z["zip"]
        estab_info = establishments_by_zip.get(zip_code)
        if estab_info is None:
            establishments = 0
            suppressed = False  # genuinely absent from ZBP results (likely near-zero)
        else:
            estab_lookup_matches += 1
            if estab_info["establishments"] is None:
                establishments = median_estab
                suppressed = True
            else:
                establishments = estab_info["establishments"]
                suppressed = False

        merged.append({
            **z,
            "growth_rate": growth_by_zip.get(zip_code),
            "establishments": establishments,
            "data_suppressed": suppressed,
            "ancestry_population": (ancestry_population_by_zip or {}).get(zip_code, {}).get("value") if ancestry_population_by_zip else None,
            "ancestry_population_moe": (ancestry_population_by_zip or {}).get(zip_code, {}).get("moe") if ancestry_population_by_zip else None,
            "housing_signal": (housing_signal_by_zip or {}).get(zip_code),
        })

    # TEMPORARY DIAGNOSTIC: if establishments_by_zip has entries but almost
    # none of them match a demographics ZIP code, that's a ZIP-format
    # mismatch (e.g. leading zeros, string vs int) between the two fetches
    # -- not a real "zero competitors everywhere" finding. Remove once resolved.
    _estab_dict_size = len(establishments_by_zip)
    _estab_sample_keys = list(establishments_by_zip.keys())[:5]
    _demographics_sample_keys = [z["zip"] for z in demographics[:5]]

    total_estab = sum(m["establishments"] for m in merged)
    total_pop = sum(m["population"] for m in merged if m["population"])
    state_per_capita = (total_estab / total_pop) if total_pop else 0

    pops = [m["population"] for m in merged if m["population"] is not None]
    growths = [m["growth_rate"] for m in merged if m["growth_rate"] is not None]
    incomes = [m["median_household_income"] for m in merged if m["median_household_income"] is not None]
    ancestries = [m["ancestry_population"] for m in merged if m["ancestry_population"] is not None] if ancestry_population_by_zip is not None else []
    # Concentration (% of the ZIP's population that is the target
    # ancestry/origin group) is a genuinely different, often more
    # important signal than raw count -- a ZIP that's 9% South Asian
    # tells you something raw counts alone hide when a much bigger ZIP
    # is 0.03% South Asian with a similar or larger absolute number.
    concentrations = []
    if ancestry_population_by_zip is not None:
        for m in merged:
            if m["ancestry_population"] is not None and m["population"]:
                concentrations.append(m["ancestry_population"] / m["population"])

    renter_pcts = []
    multifamily_pcts = []
    if housing_signal_by_zip is not None:
        for m in merged:
            if m["housing_signal"]:
                if m["housing_signal"].get("renter_pct") is not None:
                    renter_pcts.append(m["housing_signal"]["renter_pct"])
                if m["housing_signal"].get("multifamily_pct") is not None:
                    multifamily_pcts.append(m["housing_signal"]["multifamily_pct"])

    def norm(val, series, log_scale=False):
        if val is None or not series:
            return 0
        if log_scale:
            val = math.log1p(max(0, val))
            series = [math.log1p(max(0, s)) for s in series]
        lo, hi = min(series), max(series)
        if hi == lo:
            return 0.5
        return (val - lo) / (hi - lo)

    for m in merged:
        # Log-scale for population: statewide ZIP population is heavily
        # right-skewed (a handful of dense urban ZIPs vs. many small
        # towns). Linear min-max lets those few mega-ZIPs set the "max"
        # and compress every other ZIP's real differences toward 0 --
        # log-scale preserves proportional differences much better and
        # applies to every search, not just ancestry-weighted ones.
        pop_n = norm(m["population"], pops, log_scale=True)
        growth_n = norm(m["growth_rate"], growths)
        income_n = norm(m["median_household_income"], incomes)

        demand_score = (
            weights["population"] * pop_n
            + weights["growth"] * growth_n
            + weights["income"] * income_n
        )
        # TEMPORARY DIAGNOSTIC: exposes the normalized 0-1 component scores
        # so a suspicious score-compression pattern can be traced to its
        # actual source instead of guessed at. Remove once resolved.
        m["_debug_pop_n"] = round(pop_n, 4)
        m["_debug_growth_n"] = round(growth_n, 4)
        m["_debug_income_n"] = round(income_n, 4)
        m["_debug_pops_range"] = [min(pops), max(pops)] if pops else None
        m["_debug_growths_range"] = [round(min(growths), 4), round(max(growths), 4)] if growths else None
        m["_debug_incomes_range"] = [min(incomes), max(incomes)] if incomes else None
        m["_debug_pops_count"] = len(pops)
        m["_debug_growths_count"] = len(growths)
        m["_debug_incomes_count"] = len(incomes)
        m["_debug_estab_dict_size"] = _estab_dict_size
        m["_debug_estab_lookup_matches"] = estab_lookup_matches
        m["_debug_estab_sample_keys"] = _estab_sample_keys
        m["_debug_demographics_sample_keys"] = _demographics_sample_keys
        if ancestry_population_by_zip is not None:
            # Blend concentration (% of the ZIP that is this ancestry --
            # the "is this actually a community" signal) with raw count
            # (log-scaled, as a floor against a high-% ZIP that's tiny in
            # absolute terms). Concentration gets the majority weight --
            # it's the more direct answer to "is there a market here,"
            # while raw count guards against a handful of people reading
            # as 100% of a near-empty ZIP.
            count_n = norm(m["ancestry_population"], ancestries, log_scale=True)
            concentration = (m["ancestry_population"] / m["population"]) if (m["population"] and m["ancestry_population"] is not None) else None
            concentration_n = norm(concentration, concentrations)
            ancestry_n = 0.65 * concentration_n + 0.35 * count_n
            demand_score += weights["ancestry"] * ancestry_n
            m["ancestry_concentration_pct"] = round(concentration * 100, 3) if concentration is not None else None

        if housing_signal_by_zip is not None:
            # Blend renter % and multifamily % equally -- both point at
            # the same underlying "renter-heavy, no in-unit laundry"
            # profile, so neither alone is more "correct" than the other.
            renter_pct = m["housing_signal"].get("renter_pct") if m["housing_signal"] else None
            multifamily_pct = m["housing_signal"].get("multifamily_pct") if m["housing_signal"] else None
            renter_n = norm(renter_pct, renter_pcts)
            multifamily_n = norm(multifamily_pct, multifamily_pcts)
            housing_n = 0.5 * renter_n + 0.5 * multifamily_n
            demand_score += weights["housing"] * housing_n
            m["renter_pct"] = renter_pct
            m["multifamily_pct"] = multifamily_pct

        per_capita_local = (m["establishments"] / m["population"]) if m["population"] else 0
        lq = (per_capita_local / state_per_capita) if state_per_capita else 0
        opportunity_score = demand_score / (lq + EPSILON)

        m["demand_score"] = round(demand_score, 4)
        m["location_quotient"] = round(lq, 4)
        m["opportunity_score"] = round(opportunity_score, 4)
        m["service_desert_flag"] = bool(
            is_essential and m["population"] and m["population"] > 3000 and lq < 0.5
        )

    # Filter out ZIPs with negligible population -- mostly PO-box-only or
    # sparsely populated ZCTAs that would otherwise skew rankings.
    merged = [m for m in merged if m["population"] and m["population"] >= 500]
    merged.sort(key=lambda m: m["opportunity_score"], reverse=True)
    return merged


def top_n_zips(scored_zips: list[dict], n: int = 5):
    return scored_zips[:n]
