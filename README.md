# TX Market Gap Register — Pro Edition

Search any business type, get the top 5 Texas ZIP codes ranked by live
Census data (with margin of error, cost context, and daytime population
where available), see them on a map, compare candidates side by side,
save a watchlist with your own research notes, and open a Gemini-powered
Deep Research record for real, named competitors on any specific ZIP.

This build implements six professional-tool features added on top of
the lean edition, based on a comparison against how real site-selection
platforms (Esri Business Analyst, Placer.ai, CoStar) are actually built.
**Read the honesty notes below before trusting any single feature** --
they're not all equally battle-tested, and this README says exactly
which is which.

## Quick start

1. Get a free Census key: https://api.census.gov/data/key_signup.html
2. Get a free Gemini key (optional, powers Deep Research):
   https://aistudio.google.com/app/apikey
3. ```bash
   cd backend
   cp .env.example .env
   # edit .env -- add CENSUS_API_KEY (required), GEMINI_API_KEY (optional),
   # ADMIN_USERNAME/ADMIN_PASSWORD (optional, for /admin)
   python -m venv venv && source venv/bin/activate
   pip install -r requirements.txt
   uvicorn app:app --reload --port 8000
   ```
4. Open **http://localhost:8000**

## The six new features, and how much to trust each one

### 1. Margin of error (tested, high confidence)
Every population, income, and ancestry figure now shows its real ACS
margin of error (e.g. "30,000 ± 800") instead of a bare point estimate.
For summed ancestry components (e.g. the cricket affinity case), MOE is
combined using the Census Bureau's documented method for a sum of
estimates (`sqrt(sum of each component's MOE squared)`), not a naive
sum, which would overstate the uncertainty. Verified with a unit test
against the documented formula. **Known gap**: housing tenure
percentages (renter %, multi-family %) don't show MOE -- percentage/
ratio margin of error uses a different formula than the sum-based one
implemented here, and it wasn't implemented rather than risk getting it
wrong unverified.

### 2. Cost context via residential rent proxy (tested, but scope-limited by design)
Shows real ACS median gross rent per ZIP (`median_gross_rent`). **This
is residential rent, not commercial lease rates** -- there is no free,
API-accessible source of actual commercial rent-per-square-foot by ZIP
(that data is proprietary, e.g. CoStar/LoopNet). Residential rent is a
real, defensible correlate of general area cost, not a direct
measurement of what it costs to lease a storefront. Never present this
as commercial pricing.

### 3. Trade area context (tested, honestly scoped down from "real" drive-time analysis)
A true trade-area tool draws a drive-time polygon or radius buffer
around a specific site. That requires a live routing API (not available
to test here) or geocoding all ~1,800 TX ZCTAs per request (too slow
for a live search). What's actually built: for each final result, real
straight-line distance (haversine) to the OTHER already-ranked
candidates in the same search, within an adjustable radius. This is
real geography and real Census data, but it's a narrower "nearby
candidates" view, not a full sweep of every surrounding ZIP -- clearly
labeled as such in both the API response and the UI.

### 4. Daytime/workplace population via Census LEHD LODES (UNTESTED -- read before using)
This is the single least-tested part of this build. Every other data
source goes through api.census.gov's REST API, extensively tested
against real error responses during development. This instead requires
running `backend/scripts/build_workplace_population.py` once, offline,
which downloads and joins two large Census flat files (state-wide
block-level jobs data + a block-to-ZCTA crosswalk) using LEHD's
documented LODES8 format. The join/aggregation LOGIC was verified with
synthetic test data, but the actual download URLs, real column names,
and real file behavior could not be tested against the live files from
the development environment (no network access to lehd.ces.census.gov
in that sandbox). **Run the script, then sanity-check its output**
against known TX employment centers (see the script's own docstring for
specific checks) before trusting the numbers. Without running the
script, this feature just doesn't show up -- the rest of the app works
normally.

```bash
cd backend
pip install pandas --break-system-packages
python scripts/build_workplace_population.py
```

### 5. Map (Leaflet, tested for wiring/data flow, not live tile rendering)
Each search now shows a map with the top-5 results as markers, sized
and colored by opportunity score. Uses Leaflet.js (CDN) + free CartoDB
dark tiles. The backend geocoding-and-attachment logic was tested; the
actual map tile rendering in a browser couldn't be verified from this
sandbox (no browser available), so double check it actually renders
correctly the first time you run a real search.

### 6. Watchlist, comparison, export, and the backtest feedback loop (tested)
- **Watchlist**: save any result with a note; track status (watching /
  touring / negotiating / opened_thriving / opened_closed / passed).
  Persisted in `backend/analytics.db` (SQLite).
- **Comparison**: select 2+ results via checkbox, view a side-by-side
  table.
- **Export**: CSV download of current results, and a print-friendly
  view (`Print / Save PDF` uses the browser's native print-to-PDF).
- **Real feedback loop**: when a watchlist entry is marked
  `opened_thriving` or `opened_closed`, it becomes real, user-reported
  ground truth. `GET /api/admin/export-backtest-csv` (admin-gated)
  exports these directly in `backtest.py`'s expected format -- this is
  what actually closes the loop between "the tool predicted X" and "did
  X actually happen," rather than relying only on one-off manually
  researched historical cases.

## Admin dashboard

Set `ADMIN_USERNAME`/`ADMIN_PASSWORD` in `.env`, then visit `/admin`
(HTTP Basic Auth). Shows total searches, breakdown by endpoint, top
categories, and the last 100 searches. Refuses to serve at all if
credentials aren't configured -- no guessable default.

## Known data limitations (carried over from the lean edition, still true)

- No real-time competitor verification in the core ranking (that's what
  Deep Research is for, on a specific ZIP, on demand).
- ZBP suppression: small ZIP+NAICS combos show an imputed
  (statewide-median) estimate marked `data_suppressed=true`.
- No official ZIP-level population growth exists -- the growth figure
  is a proxy from two ACS vintages.
- Business catalog is curated (~70 categories) -- use `?naics=` directly
  for anything not matched.

## Project structure

```
backend/
  app.py                              FastAPI server + REST API
  config.py                           Loads backend/.env
  analytics_db.py                     SQLite: search log, Deep Research cache, watchlist
  requirements.txt
  scripts/
    build_workplace_population.py     Offline LODES preprocessing (see feature #4 above)
  data_pipeline/
    business_search.py                Free-text -> NAICS matching, ethnicity combos, NAICS bundling
    census_variable_lookup.py         Resolves ACS variable codes by label text
    ethnicity_groups.py               Ancestry/origin groups -> ACS table mapping
    fetch_zcta_demographics.py        ZIP-level population/income/growth-proxy + margin of error
    fetch_zcta_ancestry.py            ZIP-level ancestry/origin population + combined margin of error
    fetch_zcta_housing.py             ZIP-level renter %/multi-family %
    fetch_zcta_rent.py                ZIP-level median gross rent (residential, cost-context proxy)
    fetch_zbp.py                      ZIP-level existing establishments (ZBP), NAICS bundling
    workplace_population.py           Runtime loader for the offline LODES output
    geocode.py                        ZIP -> lat/lon (Zippopotam primary, Nominatim fallback)
    trade_area.py                     Nearby-ranked-candidate distance context
    gap_analysis.py                   LQ / demand / opportunity scoring
    deep_research.py                  On-demand real competitor research via Gemini + web search
frontend/
  index.html                          Search, map, comparison, watchlist, export
```

## API endpoints

- `GET /api/health` — confirms Census key + Gemini status
- `GET /api/search-business?q=korean+restaurant` — free-text -> NAICS + catalog_key matches
- `GET /api/top-zipcodes?catalog_key=...&n=5&trade_area_radius_miles=10` — ranked ZIPs with all enrichment
- `GET /api/deep-research?zip=...&label=...` — cached per zip+label; `force_refresh=true` bypasses cache
- `POST /api/watchlist` / `GET /api/watchlist` / `PATCH /api/watchlist/{id}` / `DELETE /api/watchlist/{id}`
- `GET /admin`, `GET /api/admin/stats`, `GET /api/admin/searches`, `GET /api/admin/export-backtest-csv` — admin-gated

## Geographic diversity selection (new)

A real limitation found in practice: the top 5 results kept showing the
same few statewide boomtowns over and over, regardless of what business
type was searched. Root cause: population, income, and growth all
correlate across almost every category, so the same handful of
fast-growing suburbs naturally rise to the top of any demand-weighted
ranking -- reweighting those same three inputs (however it's done)
reshuffles the same winners rather than fixing the underlying
correlation. Ancestry-weighted searches are, if anything, MORE exposed
to this, since Texas ancestry populations are themselves often
concentrated in just one or two metro pockets.

Ancestry/housing weighting is a **demand-side signal** -- it changes
which ZIP scores highest. Geographic diversity is a **selection-side
filter**, applied after scoring: it skips a candidate if it's within
`diversity_min_distance_miles` (default 20) of an already-selected
result, so the top 5 aren't just adjacent suburbs from the same metro.
If the candidate pool is too geographically clustered to find enough
diverse picks (e.g. a genuinely niche category with real demand in only
one metro), it backfills remaining slots with the next-best excluded
candidates rather than returning fewer than 5 results -- each backfilled
entry is flagged `diversity_backfill: true` in the API response and
shown as a "Same-Metro Pick" badge in the UI, so the relaxation is
visible, not hidden.

Tested against the exact real-world symptom (5 candidates clustered in
one metro plus 3 in genuinely different metros): correctly selects
across Katy, Pflugerville, and El Paso instead of returning adjacent
Dallas suburbs, and correctly falls back to backfill when a pool is
fully clustered with no diverse alternative available.

Query params: `enforce_geo_diversity` (bool, default true),
`diversity_min_distance_miles` (default 20), `diversity_pool_size`
(default 50 -- how many top Census-ranked candidates to consider before
narrowing to the final n). Toggleable in the UI under Scoring Weights.

**This is a mitigation for the symptom, not a fix for a possible root
cause found earlier and still unconfirmed**: an established-business
count mismatch (`_debug_estab_dict_size` / `_debug_estab_lookup_matches`
in the API response) that, if real, would mean the competition term in
the scoring formula isn't contributing real signal, making demand-only
correlation worse. Worth checking that diagnostic on a live search
before assuming diversity selection alone is the complete answer.

## UI/UX updates

- **Market & competition details are now always expanded** -- removed the
  click-to-expand toggle; the full data grid (establishments, LQ, rent,
  workplace population, ancestry/housing signals, trade area context)
  shows directly under each result's primary stats.
- **User feedback**: a feedback box at the bottom of the app (visible on
  both Search and Watchlist tabs) lets anyone submit free-text feedback.
  Stored in `analytics.db` and visible only to the admin, via `/admin`
  (new "User Feedback" table) or `POST/GET /api/feedback` and
  `GET /api/admin/feedback`. User-submitted text is HTML-escaped before
  rendering on the admin page -- a stored-XSS check was added and tested
  (a `<script>` payload in a feedback submission renders as inert text
  on `/admin`, not executable script).
- **Field notes text** updated to plain-language wording throughout,
  plus an added closing disclaimer: outcomes depend on execution
  strategy, not just the ranking.
