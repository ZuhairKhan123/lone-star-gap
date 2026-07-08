"""
Central config for the lean TX Market Gap tool. Loads backend/.env once,
before any other module reads a setting.

This version keeps only two external dependencies: the Census Bureau
(required, free) and Gemini (optional, free tier, powers the on-demand
Deep Research button). No POI/OSM/Google verification, no TX Comptroller
integration, no Anthropic alternative -- see README for why these were
removed.
"""

import os
from pathlib import Path
from dotenv import load_dotenv

_ENV_PATH = Path(__file__).parent / ".env"
load_dotenv(dotenv_path=_ENV_PATH)

CENSUS_API_KEY = os.environ.get("CENSUS_API_KEY", "").strip()

if not CENSUS_API_KEY:
    print(
        f"[config] WARNING: CENSUS_API_KEY is not set. "
        f"Create {_ENV_PATH} with a line like CENSUS_API_KEY=your_key_here "
        f"(get one free at https://api.census.gov/data/key_signup.html)"
    )

# Gemini: get a free key at https://aistudio.google.com/app/apikey
# Free tier covers Flash/Flash-Lite models; Search grounding has a free
# monthly allowance before per-query billing kicks in -- check current
# numbers at https://ai.google.dev/gemini-api/docs/pricing since they
# change periodically. Deep Research works without this key set; the
# button will just show a clear error until you add one.
GEMINI_API_KEY = os.environ.get("GEMINI_API_KEY", "").strip()
GEMINI_MODEL = os.environ.get("GEMINI_MODEL", "gemini-3.5-flash").strip()
# 2048 proved too tight in practice: a real Deep Research response was
# found cut off mid-sentence with no feasibility verdict at all, because
# the search-heavy prompt used most of the budget before writing the
# final answer. Raised to 4096; override if you still see truncation.
GEMINI_MAX_OUTPUT_TOKENS = int(os.environ.get("GEMINI_MAX_OUTPUT_TOKENS", "4096"))

# Data vintage (surfaced in API responses for freshness transparency)
ACS_DATA_YEAR = 2023
CBP_ZBP_DATA_YEAR = 2022

# Used by geocode.py (Nominatim fallback for ZIP -> lat/lon, needed for
# the map and trade-area radius features). Set a real contact if you use
# this beyond light personal use, per Nominatim's usage policy.
NOMINATIM_USER_AGENT = os.environ.get(
    "NOMINATIM_USER_AGENT", "tx-market-gap-pro/1.0 (personal project, no contact set)"
)

# --- Admin dashboard (optional) ---
# Protects /admin and /api/admin/* with HTTP Basic Auth. Left unset by
# default -- the admin routes refuse to serve until you set real
# credentials, rather than falling back to a guessable default. Note:
# HTTP Basic Auth sends credentials base64-encoded, not encrypted -- fine
# for local/personal use over localhost, but don't expose this over
# plain HTTP on a public network without adding TLS in front of it.
ADMIN_USERNAME = os.environ.get("ADMIN_USERNAME", "").strip()
ADMIN_PASSWORD = os.environ.get("ADMIN_PASSWORD", "").strip()
