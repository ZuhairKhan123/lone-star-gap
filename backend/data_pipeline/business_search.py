"""
Free-text business search -> NAICS code matching.

This replaces the old fixed 20-category dropdown with a much broader
lookup table plus fuzzy matching, so a user can type things like
"cell phone store", "boba tea shop", or "boutique gym" and get mapped
to the correct NAICS2017 code(s) that the Census APIs key on.

This list is a curated subset of NAICS2017 codes focused on
consumer-facing small/medium businesses (retail trade, food service,
personal services, health services, auto services, professional
services). It is NOT the full ~1,057-code NAICS table -- if you need
full coverage (e.g. manufacturing, wholesale, agriculture), download
the official NAICS 2017 code file from census.gov/naics and extend
CATALOG below, or point BUSINESS_CATALOG_FILE at a CSV with the same
shape (code, label, essential, synonyms).

Each entry: NAICS code -> (label, essential_flag, synonym keywords used
only for matching, never shown to the user).
"""

import difflib
import os
import csv

from data_pipeline.ethnicity_groups import (
    ETHNICITY_GROUPS, AFFINITY_GROUPS, COMBINABLE_NAICS,
    detect_ethnicity_modifier, get_ancestry_components,
)

# A single NAICS code frequently undercounts real competition, because
# Census classifies a business by its PRIMARY activity, not by what a
# customer would recognize as "the same kind of store." Concretely:
# corporate-operated carrier stores (T-Mobile, AT&T, Verizon company
# stores) are often classified under the carrier's own industry code
# (517312), not under retail electronics -- so a pure 443142 query can
# show "0 establishments" in a ZIP that visibly has five carrier stores.
# Similarly, big-box stores with a relevant department (Walmart selling
# groceries/electronics/pharmacy) are classified under general
# merchandise, not the specific department's own code.
#
# This bundles in the most common of those cases for categories where
# it's most likely to matter. It's a heuristic, not a guarantee --
# extend it as you find more mismatches, and treat the POI verification
# / Deep Research layers as the real check for any specific ZIP, not
# just this broader count.
COMPETITOR_NAICS_BUNDLES = {
    "443142": ["517312"],           # Electronics/cell phone stores + wireless carriers
    "445110": ["452311"],           # Grocery stores + warehouse clubs/supercenters (Walmart, Sam's, Costco)
    "446110": ["452311"],           # Pharmacies + supercenters (most have a pharmacy counter)
}


def get_competitor_naics_codes(primary_naics: str) -> list:
    """All NAICS codes to sum when counting real competition for this
    category -- the primary code plus any known bundle partners."""
    return [primary_naics] + COMPETITOR_NAICS_BUNDLES.get(primary_naics, [])

# Categories where renter percentage and multi-family housing density
# are a real, primary demand driver (e.g. laundromats) -- see
# fetch_zcta_housing.py for why this matters and how it's used.
RENTER_DEPENDENT_NAICS = {
    "812310",  # Coin-Operated Laundromat
    "812320",  # Dry Cleaning / Laundry Service
}

CATALOG = {
    # -- Food & beverage --
    "722511": ("Full-Service Restaurant", False, "sit down dining restaurant pho ramen sushi biryani kebab pupusa dim sum curry bbq barbecue"),
    "722513": ("Limited-Service / Fast Food Restaurant", False, "fast food quick service drive thru taco taqueria banh mi"),
    "722515": ("Coffee Shop / Snack & Beverage Bar", False, "coffee cafe boba bubble tea juice smoothie"),
    "445110": ("Grocery Store / Supermarket", True, "grocery supermarket food market"),
    "445120": ("Convenience Store", False, "convenience corner store gas station mart"),
    "445230": ("Fruit & Vegetable Market", False, "produce farmers market"),
    "445310": ("Beer, Wine & Liquor Store", False, "liquor store alcohol wine beer"),
    "311811": ("Retail Bakery", False, "bakery cake bread donut"),
    "722410": ("Bar / Nightclub", False, "bar pub nightclub tavern lounge"),

    # -- Retail --
    "443142": ("Electronics & Cell Phone Store", False, "cell phone cellphone mobile phone electronics wireless carrier store"),
    "444130": ("Hardware Store", False, "hardware tools"),
    "444110": ("Home Improvement / Building Materials Store", False, "home improvement lumber building supplies"),
    "444200": ("Lawn, Garden & Outdoor Equipment Store", False, "garden nursery lawn outdoor"),
    "448140": ("Family Clothing Store", False, "clothing apparel boutique fashion"),
    "448210": ("Shoe Store", False, "shoes footwear"),
    "448310": ("Jewelry Store", False, "jewelry watches"),
    "451110": ("Sporting Goods Store", False, "sporting goods sports equipment"),
    "451120": ("Hobby, Toy & Game Store", False, "toys hobby games"),
    "451211": ("Book Store", False, "bookstore books"),
    "453220": ("Gift, Novelty & Souvenir Store", False, "gift shop novelty souvenir"),
    "453991": ("Tobacco / Vape Store", False, "vape smoke shop tobacco cigar"),
    "453998": ("Pet Store (supplies)", False, "pet store pet supplies"),
    "441110": ("New Car Dealership", False, "car dealership auto dealer"),
    "441310": ("Auto Parts Store", False, "auto parts store"),
    "446110": ("Pharmacy / Drug Store", True, "pharmacy drugstore drug store"),
    "446120": ("Cosmetics & Beauty Supply Store", False, "beauty supply cosmetics store"),
    "447110": ("Gas Station (with convenience store)", False, "gas station fuel"),

    # -- Personal care & services --
    "812112": ("Hair Salon / Barbershop", False, "hair salon barber barbershop"),
    "812113": ("Nail Salon", False, "nail salon manicure pedicure"),
    "812199": ("Other Personal Care (spa, tanning, etc.)", False, "spa tanning waxing lash brow"),
    "812310": ("Coin-Operated Laundromat", False, "laundromat laundry coin wash"),
    "812320": ("Dry Cleaning / Laundry Service", False, "dry cleaner cleaners"),
    "812910": ("Pet Grooming / Boarding", False, "pet grooming boarding kennel doggy daycare"),
    "812921": ("Photofinishing / Photo Studio", False, "photo studio photography"),
    "812922": ("One-Hour Photofinishing", False, "photo print shop"),
    "811111": ("General Automotive Repair Shop", False, "auto repair mechanic garage"),
    "811121": ("Auto Body / Paint Shop", False, "body shop auto paint collision"),
    "811192": ("Car Wash", False, "car wash detailing"),
    "812111": ("Barber Shop (men's grooming)", False, "barber men's grooming"),

    # -- Health & wellness --
    "621111": ("Physician's Office (family / general)", True, "doctor's office clinic physician"),
    "621210": ("Dental Office", True, "dentist dental office"),
    "621310": ("Chiropractic Office", False, "chiropractor"),
    "621340": ("Physical Therapy Office", False, "physical therapy pt rehab"),
    "621391": ("Optometrist / Vision Center", False, "optometrist eye doctor vision glasses"),
    "621420": ("Mental Health / Counseling Center", True, "therapy counseling mental health"),
    "621491": ("Urgent Care / Walk-In Clinic", True, "urgent care walk-in clinic"),
    "621610": ("Home Health Care Services", True, "home health care aide"),
    "713940": ("Gym / Fitness Center", False, "gym fitness center crossfit workout"),
    "713950": ("Bowling Center", False, "bowling alley"),
    "812199-yoga": ("Yoga / Pilates Studio", False, "yoga pilates studio"),
    "624410": ("Child Day Care Services", True, "daycare child care preschool"),
    "624120": ("Elder / Disabled Care Services", True, "elder care senior care assisted living"),

    # -- Professional / financial services --
    "522110": ("Bank / Credit Union Branch", True, "bank credit union financial branch"),
    "524210": ("Insurance Agency", False, "insurance agent agency"),
    "531210": ("Real Estate Brokerage", False, "real estate agency brokerage realtor"),
    "541213": ("Tax Preparation Office", False, "tax prep accountant cpa"),
    "541199": ("Notary / Legal Document Services", False, "notary legal document services"),
    "561621": ("Locksmith", False, "locksmith key"),
    "812921-print": ("Print / Copy Shop", False, "print shop copy shipping fedex ups store"),

    # -- Home & trade services --
    "238220": ("Plumbing, HVAC & Electrical Contractor", False, "plumber hvac electrician contractor"),
    "561720": ("Janitorial / Cleaning Service", False, "cleaning service janitorial maid"),
    "561730": ("Landscaping Service", False, "landscaping lawn care"),
    "812930": ("Parking Lot / Garage", False, "parking garage lot"),

    # -- Entertainment / recreation / education --
    "713110": ("Amusement / Arcade", False, "arcade amusement family entertainment"),
    "611691": ("Tutoring / Test Prep Center", False, "tutoring test prep learning center"),
    "611620": ("Sports & Recreation Instruction (dance, martial arts, etc.)", False, "dance studio martial arts karate instruction"),
    "722320": ("Catering Service", False, "catering caterer"),
    "812921-photo": ("Event Photography / Videography", False, "event photography videography"),

    # -- Niche / culturally-specific categories --
    # These reuse a broad NAICS code for the Census supply-side count
    # (which can't distinguish cuisine/culture), but carry extra
    # poi_query metadata so the real-time POI verification step (OSM or
    # Google Places) can actually search for the specific thing, not
    # just "restaurant" or "grocery store" in general.
    "722511-desi": ("Desi / South Asian Restaurant", False, "desi indian pakistani bangladeshi nepali sri lankan curry tandoor biryani south asian restaurant"),
    "722511-chinese": ("Chinese Restaurant", False, "chinese restaurant szechuan cantonese dim sum"),
    "445110-chinese": ("Chinese / Asian Grocery Store", False, "chinese asian oriental grocery market"),
    "445110-desi": ("Pakistani / Indian / South Asian Grocery Store", False, "pakistani indian south asian desi grocery store market halal spices"),
    "611620-cricket": ("Cricket Academy / Club", False, "cricket academy coaching club"),
}

# ancestry_group metadata for hand-curated niche entries -- ties them
# into the same real ZIP-level ancestry population weighting as the
# dynamically-generated combos below (see get_ancestry_components).
ANCESTRY_OVERRIDES = {
    "722511-desi": {"ethnicity_keys": ["asian_indian", "pakistani", "bangladeshi"]},
    "445110-desi": {"ethnicity_keys": ["asian_indian", "pakistani", "bangladeshi"]},
    "722511-chinese": {"ethnicity_keys": ["chinese"]},
    "445110-chinese": {"ethnicity_keys": ["chinese"]},
    "611620-cricket": {"affinity_key": "cricket"},
}


def _resolve_ancestry_group(catalog_key: str):
    """Returns {'display':..., 'components':[...]} or None."""
    override = ANCESTRY_OVERRIDES.get(catalog_key)
    if not override:
        return None
    if "affinity_key" in override:
        akey = override["affinity_key"]
        return {
            "display": AFFINITY_GROUPS[akey]["display"],
            "components": get_ancestry_components(affinity_key=akey),
        }
    keys = override["ethnicity_keys"]
    components = []
    for k in keys:
        components.extend(get_ancestry_components(ethnicity_key=k))
    display = " + ".join(ETHNICITY_GROUPS[k]["display"] for k in keys)
    return {"display": display, "components": components}


def _build_dynamic_combo(base_item: dict, ethnicity_key: str):
    """
    Synthesizes a combined result on the fly for ANY base business type
    (in COMBINABLE_NAICS) + ANY ethnicity in ETHNICITY_GROUPS -- this is
    what makes "Korean nail salon" or "Ethiopian restaurant" work without
    hand-adding every combination, unlike the ANCESTRY_OVERRIDES entries
    above which are for a few specifically hand-tuned phrasings.
    """
    eth = ETHNICITY_GROUPS[ethnicity_key]
    combo_key = f"{base_item['naics']}-ethnic-{ethnicity_key}"
    combined_label = f"{eth['display']} {base_item['label']}"
    return {
        "naics": base_item["naics"],
        "catalog_key": combo_key,
        "label": combined_label,
        "essential": base_item["essential"],
        "ancestry_group": {
            "display": eth["display"],
            "components": get_ancestry_components(ethnicity_key=ethnicity_key),
        },
        "competitor_naics_codes": get_competitor_naics_codes(base_item["naics"]),
    }


def _parse_dynamic_combo_key(catalog_key: str):
    """Reconstructs a dynamic combo from its key ('{naics}-ethnic-{ethnicity_key}')
    without needing it to have been produced by a prior search_business() call --
    needed because the frontend calls lookup_by_catalog_key() in a separate request."""
    if "-ethnic-" not in catalog_key:
        return None
    naics_part, ethnicity_key = catalog_key.split("-ethnic-", 1)
    if ethnicity_key not in ETHNICITY_GROUPS:
        return None
    base_item = next((i for i in _ITEMS if i["naics"] == naics_part), None)
    if base_item is None:
        return None
    return _build_dynamic_combo(base_item, ethnicity_key)


# Generic words that describe almost any business type and carry no
# real matching signal on their own (nearly every category could be
# called a "shop," "store," or "place") -- left in, they let a single
# coincidental word decide a match against an unrelated category (e.g.
# "vietnamese pho shop" -> wrongly matching "Auto Body / Paint Shop"
# purely because both contain "shop"). Stripped from the query before
# scoring; catalog-side tokens are untouched so exact-phrase queries
# like "auto shop" still work via other real tokens.
GENERIC_FILLER_WORDS = {"shop", "store", "place", "business", "company", "spot"}


def _hand_curated_covers(catalog_key: str, ethnicity_key: str) -> bool:
    """True if the hand-curated ANCESTRY_OVERRIDES entry for catalog_key
    actually includes this specific ethnicity (directly, or as a
    component of an affinity group like cricket)."""
    override = ANCESTRY_OVERRIDES.get(catalog_key)
    if not override:
        return False
    if "ethnicity_keys" in override:
        return ethnicity_key in override["ethnicity_keys"]
    if "affinity_key" in override:
        return ethnicity_key in AFFINITY_GROUPS.get(override["affinity_key"], {}).get("components", [])
    return False


def _tokenize(text: str):
    return set(w for w in text.lower().replace("-", " ").replace("/", " ").split() if len(w) > 2)


def _catalog_items():
    items = []
    for code, (label, essential, synonyms) in CATALOG.items():
        real_code = code.split("-")[0]  # strip disambiguation suffixes like "-yoga"
        items.append({
            "naics": real_code,
            "catalog_key": code,
            "label": label,
            "essential": essential,
            "_label_tokens": _tokenize(label),
            "_synonym_tokens": _tokenize(synonyms),
        })
    return items


_ITEMS = _catalog_items()


def _token_match_score(token: str, target_tokens: set) -> float:
    if token in target_tokens:
        return 1.0
    best = 0.0
    for t in target_tokens:
        best = max(best, difflib.SequenceMatcher(None, token, t).ratio())
    return best if best > 0.82 else 0.0  # require a close match, not vague similarity


def search_business(query: str, max_results: int = 5):
    """
    Token-based fuzzy match against the catalog: each query word is
    matched against label words (weighted higher) and synonym words
    (weighted lower), so "boba tea shop" correctly finds the coffee/
    beverage-bar entry even though no single field contains that exact
    phrase, while avoiding false positives like "daycare" matching
    "doggy daycare" over the actual Child Day Care Services entry.
    """
    query = query.strip().lower()
    if not query:
        return []

    query_tokens = _tokenize(query)
    if not query_tokens:
        return []

    # Drop generic filler words unless that would leave nothing to match on
    meaningful_tokens = query_tokens - GENERIC_FILLER_WORDS
    if meaningful_tokens:
        query_tokens = meaningful_tokens

    # Detect an ethnicity modifier up front, then exclude its trigger
    # word(s) from the tokens used to score the *base* business type --
    # "vietnamese" describes the modifier, not the type of business, so
    # it shouldn't dilute/compete against "pho" when scoring which base
    # category (restaurant, grocery, etc.) the query is about.
    ethnicity_key = detect_ethnicity_modifier(query_tokens)
    base_type_tokens = query_tokens
    if ethnicity_key:
        trigger_tokens = set(ETHNICITY_GROUPS[ethnicity_key]["triggers"])
        remaining = query_tokens - trigger_tokens
        if remaining:
            base_type_tokens = remaining

    scored = []
    for item in _ITEMS:
        label_hits = sum(_token_match_score(t, item["_label_tokens"]) for t in base_type_tokens)
        synonym_hits = sum(_token_match_score(t, item["_synonym_tokens"]) for t in base_type_tokens)
        # Label matches count double -- they're the canonical business name,
        # synonyms are secondary keyword hints.
        raw_score = (2 * label_hits + synonym_hits) / (2 * len(base_type_tokens))
        scored.append((raw_score, item))

    scored.sort(key=lambda x: x[0], reverse=True)
    results = []
    for score, item in scored[:max_results]:
        if score < 0.3:
            continue
        results.append({
            "naics": item["naics"],
            "catalog_key": item["catalog_key"],
            "label": item["label"],
            "essential": item["essential"],
            "confidence": round(min(score, 1.0), 2),
                        "ancestry_group": _resolve_ancestry_group(item["catalog_key"]),
            "competitor_naics_codes": get_competitor_naics_codes(item["naics"]),
        })

    # Generic ethnicity + base-type combinator: if the query names a
    # known ancestry/nationality AND the top-matching base category is
    # combinable, synthesize a specific result (e.g. "Korean nail salon")
    # even though it was never hand-curated. Skipped if a hand-curated
    # entry already covers this exact combo (avoid duplicates).
    if ethnicity_key and results:
        top_naics = results[0]["naics"]
        # If a hand-curated entry already covers this NAICS with real
        # ancestry data (e.g. "445110-desi" covers Indian+Pakistani+
        # Bangladeshi grocery together, richer than a single-ethnicity
        # dynamic combo would be), promote it instead of shadowing it
        # with a less-specific synthesized duplicate.
        hand_curated = next(
            (r for r in results if r["naics"] == top_naics and _hand_curated_covers(r["catalog_key"], ethnicity_key)),
            None,
        )
        if hand_curated:
            results.remove(hand_curated)
            results.insert(0, hand_curated)
        elif top_naics in COMBINABLE_NAICS:
            base_item = next((i for i in _ITEMS if i["naics"] == top_naics and "-" not in i["catalog_key"]), None)
            if base_item:
                combo = _build_dynamic_combo(base_item, ethnicity_key)
                combo["confidence"] = 1.0
                results.insert(0, combo)
                results = results[:max_results]

    return results


def lookup_by_naics(naics_code: str):
    """Allows a user to bypass search entirely and enter a known NAICS code."""
    for item in _ITEMS:
        if item["naics"] == naics_code:
            return {
                "naics": item["naics"],
                "catalog_key": item["catalog_key"],
                "label": item["label"],
                "essential": item["essential"],
                "confidence": 1.0,
                                "ancestry_group": _resolve_ancestry_group(item["catalog_key"]),
                "competitor_naics_codes": get_competitor_naics_codes(item["naics"]),
            }
    return {
        "naics": naics_code,
        "catalog_key": None,
        "label": f"NAICS {naics_code} (unverified -- not in curated catalog)",
        "essential": False,
        "confidence": 0.0,
                "ancestry_group": None,
        "competitor_naics_codes": [naics_code],
    }


def lookup_by_catalog_key(catalog_key: str):
    """Allows a user to select a specific niche entry (e.g. the 'Desi restaurant'
    variant rather than the generic 'Full-Service Restaurant' that shares its NAICS
    code) directly by catalog key, bypassing the ambiguity of naics-only lookup.
    Also reconstructs dynamically-generated ethnicity combos (keys containing
    '-ethnic-') without requiring a prior search_business() call."""
    for item in _ITEMS:
        if item["catalog_key"] == catalog_key:
            return {
                "naics": item["naics"],
                "catalog_key": item["catalog_key"],
                "label": item["label"],
                "essential": item["essential"],
                "confidence": 1.0,
                                "ancestry_group": _resolve_ancestry_group(item["catalog_key"]),
                "competitor_naics_codes": get_competitor_naics_codes(item["naics"]),
            }

    dynamic = _parse_dynamic_combo_key(catalog_key)
    if dynamic:
        dynamic["confidence"] = 1.0
        return dynamic

    return None
