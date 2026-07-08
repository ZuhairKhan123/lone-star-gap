"""
Resolves an ACS detailed-table variable code (e.g. "B03001_010E") by
matching the human-readable label text (e.g. "Guatemalan"), instead of
hardcoding numeric variable suffixes from memory. Table layouts are
public but memorizing "_010E vs _011E" by hand is exactly the kind of
detail that's easy to get subtly wrong -- this resolves it against the
Census Bureau's own published variable metadata at request time, so a
wrong guess fails loudly (RuntimeError) instead of silently pulling the
wrong population number.

Metadata endpoint used: /data/{year}/acs/acs5/groups/{table}.json
This does not require CENSUS_API_KEY (metadata, not data).
"""

from data_pipeline.census_http import get_json

_group_cache: dict = {}


def get_group_variables(table: str, year: int = 2023) -> dict:
    key = (table, year)
    if key in _group_cache:
        return _group_cache[key]
    url = f"https://api.census.gov/data/{year}/acs/acs5/groups/{table}.json"
    data = get_json(url)
    variables = data.get("variables", {})
    _group_cache[key] = variables
    return variables


def resolve_variable_code(table: str, label_target: str, year: int = 2023) -> str:
    """
    Finds the estimate variable code in `table` whose label's final
    hierarchy segment matches label_target (case-insensitive). ACS
    labels look like "Estimate!!Total:!!Hispanic or Latino:!!Central
    American:!!Guatemalan:" -- we compare against the last segment.

    Raises RuntimeError (never silently guesses) if no confident match
    is found, so a typo or a table layout change surfaces immediately
    instead of quietly returning the wrong population.
    """
    variables = get_group_variables(table, year)
    target = label_target.strip().lower()

    exact_matches = []
    partial_matches = []
    for code, meta in variables.items():
        if not code.endswith("E"):  # skip margin-of-error (M) and annotation (EA/MA) variants
            continue
        label = meta.get("label", "")
        segments = [s.strip().rstrip(":") for s in label.split("!!") if s.strip()]
        if not segments:
            continue
        last = segments[-1].lower()
        if last == target:
            exact_matches.append(code)
        elif target in last:
            partial_matches.append(code)

    if exact_matches:
        # If multiple exact matches (rare), prefer the shortest label path
        # (least nested -- more likely the primary, not a sub-breakdown).
        exact_matches.sort(key=lambda c: len(variables[c]["label"]))
        return exact_matches[0]
    if partial_matches:
        partial_matches.sort(key=lambda c: len(variables[c]["label"]))
        return partial_matches[0]

    raise RuntimeError(
        f"No variable found in table {table} ({year}) matching label '{label_target}'. "
        f"The table layout may differ for this year, or the label text needs adjusting."
    )
