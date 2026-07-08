"""
Geocodes a Texas ZIP code to a lat/lon centroid. Used for the map view
and for trade-area radius aggregation (finding neighboring ZIPs within
a given distance of a candidate).

Two free providers, tried in order:

1. Zippopotam.us (https://zippopotam.us) -- purpose-built for exactly
   this (postal code -> place + lat/lon), no key, no rate limit stated.
   This is the primary provider because it's far more reliable for US
   ZIP codes specifically than #2 below.
2. OpenStreetMap Nominatim -- used as a fallback only. Its coverage of
   US ZIP codes via structured postal-code search is inconsistent (US
   ZIP codes aren't native OSM administrative boundaries the way some
   countries' postcodes are), so it's kept as a second attempt rather
   than the primary path. Usage policy: max 1 request/second, requires
   a real identifying User-Agent for anything beyond light personal use
   (set NOMINATIM_USER_AGENT in backend/.env).

Both failing is surfaced as a real, specific error -- not a generic
"no result" that hides which provider was tried or why.

Results (success or failure) are cached in-memory for the life of the
process to avoid repeat lookups across requests.
"""

import time
import requests

import config

ZIPPOPOTAM_URL = "https://api.zippopotam.us/us/{zip_code}"
NOMINATIM_URL = "https://nominatim.openstreetmap.org/search"

_cache: dict = {}
_last_nominatim_request = 0.0


def _rate_limit_nominatim():
    global _last_nominatim_request
    elapsed = time.time() - _last_nominatim_request
    if elapsed < 1.1:
        time.sleep(1.1 - elapsed)
    _last_nominatim_request = time.time()


def _try_zippopotam(zip_code: str):
    """Returns (lat, lon) on success, or raises RuntimeError with a specific reason."""
    try:
        resp = requests.get(ZIPPOPOTAM_URL.format(zip_code=zip_code), timeout=10)
    except requests.RequestException as e:
        raise RuntimeError(f"Zippopotam request failed: {e}")

    if resp.status_code == 404:
        raise RuntimeError(f"Zippopotam has no record for ZIP {zip_code}")
    if resp.status_code != 200:
        raise RuntimeError(f"Zippopotam returned HTTP {resp.status_code}")

    try:
        data = resp.json()
        places = data.get("places", [])
        if not places:
            raise RuntimeError(f"Zippopotam returned no places for ZIP {zip_code}")
        return float(places[0]["latitude"]), float(places[0]["longitude"])
    except (ValueError, KeyError, TypeError) as e:
        raise RuntimeError(f"Zippopotam response was malformed: {e}")


def _try_nominatim(zip_code: str):
    """Returns (lat, lon) on success, or raises RuntimeError with a specific reason."""
    _rate_limit_nominatim()
    try:
        resp = requests.get(
            NOMINATIM_URL,
            params={"postalcode": zip_code, "country": "US", "state": "Texas", "format": "json", "limit": 1},
            headers={"User-Agent": config.NOMINATIM_USER_AGENT},
            timeout=15,
        )
    except requests.RequestException as e:
        raise RuntimeError(f"Nominatim request failed: {e}")

    if resp.status_code != 200:
        raise RuntimeError(f"Nominatim returned HTTP {resp.status_code}")

    try:
        results = resp.json()
    except ValueError:
        raise RuntimeError("Nominatim did not return valid JSON")

    if not results:
        raise RuntimeError(f"Nominatim has no record for ZIP {zip_code}")

    return float(results[0]["lat"]), float(results[0]["lon"])


def geocode_zip(zip_code: str):
    """
    Returns (lat, lon) for a TX ZIP code, or raises RuntimeError with a
    specific, real reason if both providers fail (never a silent/generic
    failure).
    """
    if zip_code in _cache:
        result = _cache[zip_code]
        if isinstance(result, Exception):
            raise result
        return result

    errors = []
    for name, fn in (("Zippopotam", _try_zippopotam), ("Nominatim", _try_nominatim)):
        try:
            coords = fn(zip_code)
            _cache[zip_code] = coords
            return coords
        except RuntimeError as e:
            errors.append(f"{name}: {e}")

    final_error = RuntimeError(f"Could not geocode ZIP {zip_code} -- " + "; ".join(errors))
    _cache[zip_code] = final_error
    raise final_error
