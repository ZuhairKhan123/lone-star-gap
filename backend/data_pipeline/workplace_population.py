"""
Loads the workplace/daytime population lookup precomputed by
scripts/build_workplace_population.py, if it exists. This is entirely
optional -- the rest of the app works normally without it, and simply
omits daytime population from results until the offline script has been
run. See that script's docstring for why this exists and its honest
data-quality caveats.
"""

import json
from pathlib import Path

_PATH = Path(__file__).parent.parent / "workplace_population.json"
_cache = None
_loaded = False


def get_workplace_population() -> dict:
    """Returns {zip: job_count} or {} if the precomputed file doesn't exist yet."""
    global _cache, _loaded
    if _loaded:
        return _cache
    _loaded = True
    if not _PATH.exists():
        _cache = {}
        return _cache
    try:
        with open(_PATH) as f:
            _cache = json.load(f)
    except (json.JSONDecodeError, OSError):
        _cache = {}
    return _cache


def is_available() -> bool:
    return bool(get_workplace_population())
