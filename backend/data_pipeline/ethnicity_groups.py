"""
Reference table of major ancestry/national-origin groups with strong
Texas presence, each mapped to the ACS table + label needed to pull
real ZIP-level population for that group (used as a demand-side
weighting factor, not just a POI search modifier).

Three ACS tables cover different parts of this, verified during
development (see conversation history / README):
  - B03001: Hispanic or Latino Origin by Specific Origin
  - B02015: Asian Alone by Selected Groups
  - B04006: People Reporting Ancestry (covers European, Middle Eastern/
    North African, Sub-Saharan African, and Caribbean groups -- NOT
    Asian or Hispanic groups, which live in the two tables above)

"triggers": tokens that must ALL appear in the search query for this
group to be detected (usually one word; multi-word nationalities like
"Puerto Rican" require both).
"osm_regex": used to filter real-time POI search results by name.

This is a curated ~30-group starting set, not exhaustive. Extending it
is just adding another entry -- the lookup logic (census_variable_lookup.py)
resolves the actual variable code at request time, so no numeric Census
codes need to be memorized or hardcoded here.
"""

ETHNICITY_GROUPS = {
    # -- Hispanic / Latino (table B03001) --
    "mexican": {"table": "B03001", "label": "Mexican", "display": "Mexican", "triggers": ["mexican"], "osm_regex": "mexican|taqueria|taco"},
    "salvadoran": {"table": "B03001", "label": "Salvadoran", "display": "Salvadoran", "triggers": ["salvadoran"], "osm_regex": "salvadoran|pupusa"},
    "guatemalan": {"table": "B03001", "label": "Guatemalan", "display": "Guatemalan", "triggers": ["guatemalan"], "osm_regex": "guatemalan"},
    "honduran": {"table": "B03001", "label": "Honduran", "display": "Honduran", "triggers": ["honduran"], "osm_regex": "honduran"},
    "cuban": {"table": "B03001", "label": "Cuban", "display": "Cuban", "triggers": ["cuban"], "osm_regex": "cuban"},
    "colombian": {"table": "B03001", "label": "Colombian", "display": "Colombian", "triggers": ["colombian"], "osm_regex": "colombian"},
    "puerto_rican": {"table": "B03001", "label": "Puerto Rican", "display": "Puerto Rican", "triggers": ["puerto", "rican"], "osm_regex": "puerto rican|boricua"},
    "dominican": {"table": "B03001", "label": "Dominican (Dominican Republic)", "display": "Dominican", "triggers": ["dominican"], "osm_regex": "dominican"},

    # -- Asian (table B02015) --
    "asian_indian": {"table": "B02015", "label": "Asian Indian", "display": "Indian", "triggers": ["indian"], "osm_regex": "indian|desi|tandoor|curry"},
    "chinese": {"table": "B02015", "label": "Chinese", "display": "Chinese", "triggers": ["chinese"], "osm_regex": "chinese|szechuan|sichuan|cantonese"},
    "vietnamese": {"table": "B02015", "label": "Vietnamese", "display": "Vietnamese", "triggers": ["vietnamese"], "osm_regex": "vietnamese|pho|banh mi"},
    "filipino": {"table": "B02015", "label": "Filipino", "display": "Filipino", "triggers": ["filipino"], "osm_regex": "filipino|pinoy"},
    "korean": {"table": "B02015", "label": "Korean", "display": "Korean", "triggers": ["korean"], "osm_regex": "korean|k-bbq"},
    "pakistani": {"table": "B02015", "label": "Pakistani", "display": "Pakistani", "triggers": ["pakistani"], "osm_regex": "pakistani|halal"},
    "japanese": {"table": "B02015", "label": "Japanese", "display": "Japanese", "triggers": ["japanese"], "osm_regex": "japanese|ramen|sushi"},
    "bangladeshi": {"table": "B02015", "label": "Bangladeshi", "display": "Bangladeshi", "triggers": ["bangladeshi"], "osm_regex": "bangladeshi"},
    "thai": {"table": "B02015", "label": "Thai", "display": "Thai", "triggers": ["thai"], "osm_regex": "thai"},
    "cambodian": {"table": "B02015", "label": "Cambodian", "display": "Cambodian", "triggers": ["cambodian"], "osm_regex": "cambodian|khmer"},

    # -- Ancestry: European / MENA / African / Caribbean (table B04006) --
    "nigerian": {"table": "B04006", "label": "Nigerian", "display": "Nigerian", "triggers": ["nigerian"], "osm_regex": "nigerian|afrobeat"},
    "ethiopian": {"table": "B04006", "label": "Ethiopian", "display": "Ethiopian", "triggers": ["ethiopian"], "osm_regex": "ethiopian|injera"},
    "ghanaian": {"table": "B04006", "label": "Ghanaian", "display": "Ghanaian", "triggers": ["ghanaian"], "osm_regex": "ghanaian"},
    "somali": {"table": "B04006", "label": "Somali", "display": "Somali", "triggers": ["somali"], "osm_regex": "somali|halal"},
    "lebanese": {"table": "B04006", "label": "Lebanese", "display": "Lebanese", "triggers": ["lebanese"], "osm_regex": "lebanese|mediterranean"},
    "iranian": {"table": "B04006", "label": "Iranian", "display": "Iranian / Persian", "triggers": ["iranian"], "osm_regex": "iranian|persian"},
    "german": {"table": "B04006", "label": "German", "display": "German", "triggers": ["german"], "osm_regex": "german|biergarten"},
    "irish": {"table": "B04006", "label": "Irish", "display": "Irish", "triggers": ["irish"], "osm_regex": "irish"},
    "italian": {"table": "B04006", "label": "Italian", "display": "Italian", "triggers": ["italian"], "osm_regex": "italian|trattoria|pizzeria"},
    "jamaican": {"table": "B04006", "label": "Jamaican", "display": "Jamaican", "triggers": ["jamaican"], "osm_regex": "jamaican|jerk"},
    "haitian": {"table": "B04006", "label": "Haitian", "display": "Haitian", "triggers": ["haitian"], "osm_regex": "haitian"},
}

# Business categories a detected ethnicity modifier is allowed to combine
# with (keyed by base NAICS code). Combining with e.g. "auto repair" or
# "bank" would produce a nonsensical/unverifiable niche category, so this
# is deliberately scoped to categories where cultural specialization is a
# real, common, and searchable business pattern.
COMBINABLE_NAICS = {
    "722511",  # Full-Service Restaurant
    "722513",  # Limited-Service / Fast Food Restaurant
    "722515",  # Coffee Shop / Snack & Beverage Bar
    "445110",  # Grocery Store / Supermarket
    "812112",  # Hair Salon / Barbershop
    "812113",  # Nail Salon
    "812320",  # Dry Cleaning / Laundry Service
}

# Sport/activity -> relevant ancestry groups, as a heuristic affinity
# proxy. This is NOT a direct measurement -- Census does not survey
# sport or activity interest. It sums the population of the listed
# groups as a directional demand signal, clearly labeled as inferred.
AFFINITY_GROUPS = {
    "cricket": {
        "display": "Cricket-affinity communities (South Asian + Caribbean ancestry)",
        "components": ["asian_indian", "pakistani", "bangladeshi", "jamaican"],
    },
}


def detect_ethnicity_modifier(query_tokens: set):
    """Returns the ETHNICITY_GROUPS key for the first group whose triggers
    are all present in query_tokens, or None."""
    for key, info in ETHNICITY_GROUPS.items():
        if all(t in query_tokens for t in info["triggers"]):
            return key
    return None


def get_ancestry_components(ethnicity_key: str = None, affinity_key: str = None):
    """
    Returns a list of {table, label, display} dicts to sum population
    across for a given ethnicity or affinity group. Exactly one of
    ethnicity_key / affinity_key should be provided.
    """
    if affinity_key and affinity_key in AFFINITY_GROUPS:
        keys = AFFINITY_GROUPS[affinity_key]["components"]
        return [
            {"table": ETHNICITY_GROUPS[k]["table"], "label": ETHNICITY_GROUPS[k]["label"], "display": ETHNICITY_GROUPS[k]["display"]}
            for k in keys if k in ETHNICITY_GROUPS
        ]
    if ethnicity_key and ethnicity_key in ETHNICITY_GROUPS:
        g = ETHNICITY_GROUPS[ethnicity_key]
        return [{"table": g["table"], "label": g["label"], "display": g["display"]}]
    return []
