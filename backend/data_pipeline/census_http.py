"""
Shared request helper for all Census API calls.

The Census API returns plain-text (non-JSON) error bodies for a lot of
common mistakes -- a missing/invalid key, a bad geography clause, an
unsupported variable, etc. If you call .json() directly on one of those
responses you get an unhelpful "Expecting value: line 2 column 1 (char 1)"
error that tells you nothing. This wrapper checks the response first and
raises an error that includes Census's actual message.
"""

import requests


def get_json(url: str, timeout: int = 60):
    resp = requests.get(url, timeout=timeout)

    if resp.status_code != 200:
        raise RuntimeError(
            f"Census API returned HTTP {resp.status_code}. "
            f"Response body: {resp.text.strip()[:400]!r}"
        )

    try:
        return resp.json()
    except ValueError:
        raise RuntimeError(
            "Census API did not return valid JSON (this almost always means "
            "the request was rejected before it ran a query -- most commonly "
            "a missing/invalid CENSUS_API_KEY, or a malformed request). "
            f"Raw response body: {resp.text.strip()[:400]!r}"
        )
