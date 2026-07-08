"""
TX Market Gap — lean edition.

Core functionality only: search a business type, get the top 5 Texas
ZIP codes ranked by live Census data (population, growth, income,
competition, and real ancestry/housing data where relevant to the
category), plus an on-demand "Deep Research" button powered by Gemini +
web search for real named competitors on a specific ZIP.

Removed from the full version: OSM/Google real-time POI verification,
TX Comptroller cross-check, dual-source reconciliation, the Anthropic
Deep Research alternative, category clustering-penalty re-ranking, and
the county-level endpoint. See README for why.

Run with:
    cp .env.example .env   # add your CENSUS_API_KEY (required) and
                            # GEMINI_API_KEY (optional, for Deep Research)
    pip install -r requirements.txt
    uvicorn app:app --reload --port 8000
"""

import os
import secrets
import datetime
from functools import lru_cache

from fastapi import FastAPI, HTTPException, Query, Depends, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.staticfiles import StaticFiles
from fastapi.responses import HTMLResponse
from fastapi.security import HTTPBasic, HTTPBasicCredentials
from pydantic import BaseModel

import config  # noqa: F401  -- loads backend/.env before any data_pipeline import below
import analytics_db

from data_pipeline.business_search import search_business, lookup_by_naics, lookup_by_catalog_key, RENTER_DEPENDENT_NAICS
from data_pipeline.gap_analysis import compute_zip_opportunity_scores, top_n_zips
from data_pipeline.fetch_zcta_demographics import fetch_zcta_demographics, fetch_zcta_growth_proxy
from data_pipeline.fetch_zbp import fetch_zip_establishments_by_naics_bundle
from data_pipeline.fetch_zcta_ancestry import fetch_zcta_ancestry_population
from data_pipeline.fetch_zcta_housing import fetch_renter_percentage, fetch_multifamily_percentage
from data_pipeline.fetch_zcta_rent import fetch_median_gross_rent
from data_pipeline.workplace_population import get_workplace_population, is_available as workplace_data_available
from data_pipeline.trade_area import compute_trade_area_context, geocode_pool, select_geographically_diverse
from data_pipeline.deep_research import research_zip

CENSUS_API_KEY = config.CENSUS_API_KEY
security = HTTPBasic(auto_error=False)


def require_admin(credentials: HTTPBasicCredentials = Depends(security)):
    """HTTP Basic Auth gate for /admin and /api/admin/* -- refuses to
    serve at all if ADMIN_USERNAME/ADMIN_PASSWORD aren't configured,
    rather than falling back to a guessable default. Checks config
    state before demanding credentials, so an unconfigured deployment
    gets a clear "not set up" message instead of a generic auth prompt."""
    if not config.ADMIN_USERNAME or not config.ADMIN_PASSWORD:
        raise HTTPException(
            status_code=503,
            detail="Admin dashboard is not configured. Set ADMIN_USERNAME and ADMIN_PASSWORD "
                   "in backend/.env to enable it.",
        )
    if credentials is None:
        raise HTTPException(status_code=401, detail="Not authenticated", headers={"WWW-Authenticate": "Basic"})
    correct_username = secrets.compare_digest(credentials.username, config.ADMIN_USERNAME)
    correct_password = secrets.compare_digest(credentials.password, config.ADMIN_PASSWORD)
    if not (correct_username and correct_password):
        raise HTTPException(
            status_code=401,
            detail="Invalid admin credentials",
            headers={"WWW-Authenticate": "Basic"},
        )
    return credentials.username


app = FastAPI(title="TX Market Gap API (lean)")

app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],
    allow_methods=["*"],
    allow_headers=["*"],
)


@lru_cache(maxsize=1)
def _zip_demographics():
    return fetch_zcta_demographics()


@lru_cache(maxsize=1)
def _zip_growth():
    return fetch_zcta_growth_proxy()


@app.get("/api/health")
def health():
    if not CENSUS_API_KEY:
        return {
            "status": "degraded",
            "reason": "CENSUS_API_KEY is not set -- requests will fail. Create backend/.env with "
                      "CENSUS_API_KEY=your_key_here. Get a free key at "
                      "https://api.census.gov/data/key_signup.html",
        }

    deep_research_status = {"provider": "gemini"}
    if not config.GEMINI_API_KEY:
        deep_research_status["warning"] = (
            "GEMINI_API_KEY is not set. The Deep Research button will fail until you add one "
            "(free at https://aistudio.google.com/app/apikey)."
        )

    return {
        "status": "ok",
        "data_source": "live Census Bureau APIs (ACS 5-Year, ZBP)",
        "deep_research": deep_research_status,
    }


@app.get("/api/search-business")
def search(q: str = Query(..., min_length=2), request: Request = None):
    """Free-text search: 'boba tea shop' -> matching NAICS categories."""
    results = search_business(q)
    analytics_db.log_search(
        "search-business", query=q,
        client_ip=request.client.host if request and request.client else None,
        extra={"match_count": len(results), "top_match": results[0]["label"] if results else None},
    )
    if not results:
        return {
            "query": q,
            "matches": [],
            "message": "No close match found in the curated catalog. "
                       "If you know the NAICS code, pass it directly via ?naics=",
        }
    return {"query": q, "matches": results}


@app.get("/api/top-zipcodes")
def top_zipcodes(
    naics: str = Query(None, description="6-digit NAICS2017 code (use /api/search-business to find it)"),
    catalog_key: str = Query(None, description="Preferred over naics -- disambiguates niche entries "
                                                 "(e.g. Desi restaurant) that share a NAICS code with a "
                                                 "generic category. Returned by /api/search-business."),
    n: int = 5,
    weight_population: float = 0.4,
    weight_growth: float = 0.3,
    weight_income: float = 0.3,
    weight_ancestry: float = None,
    enforce_geo_diversity: bool = Query(True, description="Skips a candidate if it's within "
                                         "diversity_min_distance_miles of an already-selected result, "
                                         "so the top 5 aren't just the same metro's adjacent suburbs. "
                                         "Backfills with the next-best excluded candidate if the pool "
                                         "is too clustered to find enough diverse picks."),
    diversity_min_distance_miles: float = Query(20.0, ge=0, le=200),
    diversity_pool_size: int = Query(50, ge=5, le=200, description="How many top Census-ranked "
                                      "candidates to consider for diversity selection, before "
                                      "narrowing to the final n."),
    include_trade_area: bool = Query(True, description="Adds nearby-candidate context for each "
                                      "final result (real distance to other ranked candidates, not "
                                      "a full drive-time trade area -- see README)."),
    trade_area_radius_miles: float = Query(10.0, ge=1, le=50),
    request: Request = None,
):
    if catalog_key:
        business = lookup_by_catalog_key(catalog_key)
        if business is None:
            raise HTTPException(status_code=404, detail=f"Unknown catalog_key '{catalog_key}'")
    elif naics:
        business = lookup_by_naics(naics)
    else:
        raise HTTPException(status_code=400, detail="Provide either naics or catalog_key")

    naics_code = business["naics"]
    competitor_naics_codes = business.get("competitor_naics_codes") or [naics_code]

    try:
        demographics = _zip_demographics()
        growth = _zip_growth()
        establishments = fetch_zip_establishments_by_naics_bundle(competitor_naics_codes)
    except Exception as e:
        raise HTTPException(status_code=502, detail=f"Census API request failed: {e}")

    # Rent (residential, used as a cost-context PROXY -- see
    # fetch_zcta_rent.py for why this isn't the same as commercial lease
    # rates). Non-fatal if it fails -- cost context is a nice-to-have,
    # not core to the ranking itself.
    try:
        rent_by_zip = fetch_median_gross_rent()
    except RuntimeError:
        rent_by_zip = {}

    workplace_pop_by_zip = get_workplace_population()  # {} if the offline script hasn't been run yet

    ancestry_note = None
    ancestry_population = None
    ancestry_group = business.get("ancestry_group")
    if ancestry_group and ancestry_group.get("components"):
        try:
            ancestry_population = fetch_zcta_ancestry_population(ancestry_group["components"])
            ancestry_note = (
                f" Demand ranking is additionally weighted by real ZIP-level population of "
                f"{ancestry_group['display']} (auto-applied because this search matched a "
                f"culturally-specific category) -- pulled from ACS ancestry/origin tables, not a "
                f"synthetic estimate. This is a proxy: ancestry/origin population correlates with "
                f"but doesn't guarantee actual demand for this specific business."
            )
        except RuntimeError as e:
            ancestry_note = f" Ancestry-based demand weighting was requested but failed ({e}) -- falling back to generic demand scoring."

    housing_note = None
    housing_signal = None
    if naics_code in RENTER_DEPENDENT_NAICS:
        try:
            renter_pct_by_zip = fetch_renter_percentage()
            multifamily_pct_by_zip = fetch_multifamily_percentage()
            housing_signal = {
                z: {
                    "renter_pct": renter_pct_by_zip.get(z),
                    "multifamily_pct": multifamily_pct_by_zip.get(z),
                }
                for z in set(renter_pct_by_zip) | set(multifamily_pct_by_zip)
            }
            housing_note = (
                " Demand ranking is additionally weighted by real ZIP-level renter percentage and "
                "multi-family housing density (auto-applied for this category, which depends on "
                "housing tenure/structure more than population or income) -- pulled from ACS "
                "housing tenure and units-in-structure tables, not a synthetic estimate."
            )
        except RuntimeError as e:
            housing_note = f" Housing-based demand weighting was requested but failed ({e}) -- falling back to generic demand scoring."

    weights = {"population": weight_population, "growth": weight_growth, "income": weight_income}
    scored = compute_zip_opportunity_scores(
        demographics, growth, establishments, weights, business["essential"],
        ancestry_population_by_zip=ancestry_population,
        weight_ancestry=weight_ancestry,
        housing_signal_by_zip=housing_signal,
    )

    if enforce_geo_diversity:
        # Geocode a wider pool BEFORE picking the final n -- diversity
        # selection needs to know the geography of candidates beyond
        # just the naive top n to have anything to choose between.
        wide_pool = top_n_zips(scored, diversity_pool_size)
        try:
            pool_coords = geocode_pool([z["zip"] for z in wide_pool])
        except Exception:
            pool_coords = {}
        if pool_coords:
            top = select_geographically_diverse(wide_pool, pool_coords, n, diversity_min_distance_miles)
        else:
            # Geocoding failed entirely -- fail open to the plain ranking
            # rather than silently returning fewer than n results.
            top = top_n_zips(scored, n)
            pool_coords = {}
    else:
        top = top_n_zips(scored, n)
        pool_coords = {}

    # Attach rent (cost proxy) and workplace/daytime population (if the
    # offline LODES script has been run) to each final result.
    for z in top:
        rent_info = rent_by_zip.get(z["zip"])
        z["median_gross_rent"] = rent_info["value"] if rent_info else None
        z["median_gross_rent_moe"] = rent_info["moe"] if rent_info else None
        z["workplace_population"] = workplace_pop_by_zip.get(z["zip"])

    # Geocode the final top results for map display -- reuses the
    # diversity pass's coords when available (no duplicate geocoding),
    # kept independent of include_trade_area so the map works even if
    # that's toggled off.
    try:
        top_coords = {z["zip"]: pool_coords[z["zip"]] for z in top if z["zip"] in pool_coords} or geocode_pool([z["zip"] for z in top])
        for z in top:
            coords = top_coords.get(z["zip"])
            z["lat"] = coords[0] if coords else None
            z["lon"] = coords[1] if coords else None
    except Exception:
        for z in top:
            z["lat"], z["lon"] = None, None

    trade_area_context = None
    if include_trade_area and top:
        # Widen to a larger already-ranked candidate pool for "nearby
        # candidates" context -- see trade_area.py for the honest scope
        # note on why this isn't a full drive-time trade-area analysis.
        candidate_pool = top_n_zips(scored, 30)
        try:
            trade_area_context = compute_trade_area_context(top, candidate_pool, trade_area_radius_miles)
            for z in top:
                z["trade_area"] = trade_area_context.get(z["zip"])
        except Exception:
            # Geocoding is best-effort context, not core to the ranking --
            # a failure here shouldn't break the whole search.
            for z in top:
                z["trade_area"] = {"available": False, "reason": "Trade-area lookup failed for this search."}

    analytics_db.log_search(
        "top-zipcodes", query=business["label"], label=business.get("catalog_key"),
        client_ip=request.client.host if request and request.client else None,
        extra={
            "top_zip": top[0]["zip"] if top else None,
            "top_opportunity_score": top[0]["opportunity_score"] if top else None,
            "weights": {"population": weight_population, "growth": weight_growth, "income": weight_income},
            "ancestry_weighted": ancestry_group is not None,
            "housing_weighted": naics_code in RENTER_DEPENDENT_NAICS,
        },
    )

    return {
        "naics": naics_code,
        "competitor_naics_codes": competitor_naics_codes,
        "catalog_key": business.get("catalog_key"),
        "label": business["label"],
        "essential": business["essential"],
        "match_confidence": business["confidence"],
        "data_source": "live",
        "data_freshness": {
            "fetched_at": datetime.datetime.utcnow().isoformat() + "Z",
            "acs_demographics_vintage": f"{config.ACS_DATA_YEAR} 5-Year Estimates",
            "business_patterns_vintage": str(config.CBP_ZBP_DATA_YEAR),
            "note": "ACS/ZBP vintages are the most recent Census has published as of this build -- "
                    "they update annually, not continuously. Population/growth figures are cached "
                    "in-memory for this server process's lifetime (restart to force a refresh); "
                    "establishment counts and ancestry/housing data are fetched fresh on every request.",
        },
        "ancestry_weighting": {
            "display": ancestry_group["display"],
            "applied": ancestry_population is not None,
        } if ancestry_group else None,
        "housing_weighting": {
            "applied": housing_signal is not None,
        } if naics_code in RENTER_DEPENDENT_NAICS else None,
        "workplace_data_available": workplace_data_available(),
        "geo_diversity": {
            "enforced": enforce_geo_diversity,
            "min_distance_miles": diversity_min_distance_miles,
        },
        "rent_proxy_note": "median_gross_rent is RESIDENTIAL rent (ACS), used as a cost-context "
                            "proxy since no free commercial lease-rate data exists by ZIP -- not "
                            "actual commercial rent.",
        "note": "Population growth for each ZIP code is estimated by comparing two different "
                "5-year Census surveys, since official yearly numbers aren't available. If a "
                "business count is marked as \"suppressed,\" it means the Census Bureau hid the "
                "exact number to protect privacy; we filled these gaps using the statewide "
                "average, so you should treat competition levels in those areas as an average. "
                "This ranking covers the whole state based on Census data and isn't updated in "
                "real-time, so use the \"Deep Research\" button for the latest details on a "
                "specific ZIP. Finally, numbers with a \"\u00b1\" symbol are estimates with a "
                "margin of error."
                + (ancestry_note or "")
                + (housing_note or "")
                + " The success of your business in the recommended zip codes is entirely "
                  "dependent on the strategy you adopt in execution.",
        "top_zipcodes": top,
    }


@app.get("/api/deep-research")
def deep_research(
    zip: str = Query(..., description="ZIP code to research"),
    label: str = Query(..., description="Business label, e.g. 'Pakistani / Indian / South Asian Grocery Store'"),
    population: int = Query(None),
    median_household_income: int = Query(None),
    growth_rate: float = Query(None),
    establishments: int = Query(None),
    ancestry_population: int = Query(None),
    ancestry_display: str = Query(None),
    force_refresh: bool = Query(False, description="Bypass the cache and query Gemini fresh. "
                                                     "Default is cache-first: a real-world test found "
                                                     "the same ZIP+category could get a completely "
                                                     "different, contradictory verdict on separate "
                                                     "Deep Research calls, so repeat views are cached "
                                                     "for a stable answer instead."),
    request: Request = None,
):
    """
    On-demand real research for ONE ZIP: named real competitors, review
    context, and a feasibility verdict via Gemini + live web search.
    Not called automatically -- real cost/latency, triggered only when
    the user asks for this specific ZIP.

    Cached per (zip, label) -- repeat views return the same stable
    answer instead of risking a different, possibly contradictory
    result from a fresh LLM+search call every time.
    """
    client_ip = request.client.host if request and request.client else None

    if not force_refresh:
        cached = analytics_db.get_cached_deep_research(zip, label)
        if cached:
            analytics_db.log_search(
                "deep-research", query=zip, label=label, client_ip=client_ip,
                extra={"cached": True},
            )
            return {
                "zip": zip, "label": label,
                "narrative": cached["narrative"], "model": cached["model"], "provider": cached["provider"],
                "cached": True, "cached_at": cached["created_at"],
            }

    census_context = {
        "Population": population,
        "Median household income": f"${median_household_income:,}" if median_household_income else None,
        "5-year population growth (approx)": f"{growth_rate*100:.1f}%" if growth_rate is not None else None,
        "Existing establishments in this broad category (Census)": establishments,
    }
    if ancestry_population is not None and ancestry_display:
        census_context[f"{ancestry_display} population (ACS ancestry/origin data)"] = ancestry_population

    try:
        result = research_zip(zip, label, census_context)
    except RuntimeError as e:
        analytics_db.log_search(
            "deep-research", query=zip, label=label, client_ip=client_ip,
            extra={"cached": False, "error": str(e)[:200]},
        )
        raise HTTPException(status_code=502, detail=str(e))

    # Only successful results get cached -- a failure (e.g. quota
    # exhaustion) shouldn't be remembered forever, since it's worth
    # retrying once the underlying issue clears.
    analytics_db.set_cached_deep_research(zip, label, result["narrative"], result["model"], result["provider"])
    analytics_db.log_search(
        "deep-research", query=zip, label=label, client_ip=client_ip,
        extra={"cached": False},
    )

    return {"zip": zip, "label": label, "cached": False, **result}


class WatchlistAdd(BaseModel):
    zip: str
    label: str
    catalog_key: str = None
    opportunity_score: float = None
    notes: str = ""


class WatchlistUpdate(BaseModel):
    notes: str = None
    status: str = None


@app.post("/api/watchlist")
def watchlist_add(entry: WatchlistAdd):
    entry_id = analytics_db.add_to_watchlist(
        entry.zip, entry.label, catalog_key=entry.catalog_key,
        opportunity_score=entry.opportunity_score, notes=entry.notes,
    )
    return {"id": entry_id}


@app.get("/api/watchlist")
def watchlist_list():
    return {"watchlist": analytics_db.get_watchlist(), "valid_statuses": sorted(analytics_db.VALID_STATUSES)}


@app.patch("/api/watchlist/{entry_id}")
def watchlist_update(entry_id: int, update: WatchlistUpdate):
    try:
        analytics_db.update_watchlist_entry(entry_id, notes=update.notes, status=update.status)
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e))
    return {"ok": True}


@app.delete("/api/watchlist/{entry_id}")
def watchlist_delete(entry_id: int):
    analytics_db.delete_from_watchlist(entry_id)
    return {"ok": True}


class FeedbackSubmit(BaseModel):
    message: str
    page_context: str = None


@app.post("/api/feedback")
def feedback_submit(entry: FeedbackSubmit, request: Request = None):
    message = entry.message.strip()
    if not message:
        raise HTTPException(status_code=400, detail="Feedback message can't be empty.")
    analytics_db.add_feedback(
        message, page_context=entry.page_context,
        client_ip=request.client.host if request and request.client else None,
    )
    return {"ok": True}


@app.get("/api/admin/feedback")
def admin_feedback(limit: int = Query(200, le=1000), admin: str = Depends(require_admin)):
    return {"feedback": analytics_db.get_feedback(limit)}


@app.get("/api/admin/export-backtest-csv")
def admin_export_backtest_csv(admin: str = Depends(require_admin)):
    """
    Exports watchlist entries with a real, user-reported terminal
    outcome (opened_thriving / opened_closed) in backtest.py's expected
    CSV format -- this is the actual feedback loop: as real outcomes
    accumulate from people using this tool, they become real ground
    truth for measuring the tool's own accuracy, rather than relying
    only on manually-curated historical cases. Admin-gated since this
    touches user-reported business outcome data.
    """
    csv_text, count = analytics_db.export_watchlist_to_backtest_csv()
    from fastapi.responses import PlainTextResponse
    return PlainTextResponse(
        content=csv_text, media_type="text/csv",
        headers={"Content-Disposition": f"attachment; filename=backtest_cases_from_watchlist.csv"},
    )


@app.get("/api/admin/stats")
def admin_stats(admin: str = Depends(require_admin)):
    return analytics_db.get_search_stats()


@app.get("/api/admin/searches")
def admin_searches(limit: int = Query(200, le=1000), admin: str = Depends(require_admin)):
    return {"searches": analytics_db.get_recent_searches(limit)}


@app.get("/admin", response_class=HTMLResponse)
def admin_dashboard(admin: str = Depends(require_admin)):
    import html as html_lib
    stats = analytics_db.get_search_stats()
    recent = analytics_db.get_recent_searches(100)
    feedback = analytics_db.get_feedback(100)

    def esc(v):
        return html_lib.escape(str(v)) if v is not None else ""

    endpoint_rows = "".join(
        f"<tr><td>{esc(e['endpoint'])}</td><td>{esc(e['c'])}</td></tr>" for e in stats["by_endpoint"]
    )
    category_rows = "".join(
        f"<tr><td>{esc(c['query'])}</td><td>{esc(c['c'])}</td></tr>" for c in stats["top_categories"]
    )
    search_rows = "".join(
        f"<tr><td>{esc(s['timestamp'])}</td><td>{esc(s['endpoint'])}</td><td>{esc(s['query'])}</td>"
        f"<td>{esc(s['label'])}</td><td>{esc(s['client_ip'])}</td><td>{esc(s['extra'])}</td></tr>"
        for s in recent
    )
    feedback_rows = "".join(
        f"<tr><td>{esc(f['timestamp'])}</td><td>{esc(f['page_context'])}</td>"
        f"<td>{esc(f['client_ip'])}</td><td>{esc(f['message'])}</td></tr>"
        for f in feedback
    )

    html = f"""<!DOCTYPE html>
<html><head><meta charset="UTF-8"><title>Admin — TX Market Gap Register</title>
<link href="https://fonts.googleapis.com/css2?family=Source+Serif+4:wght@700&family=IBM+Plex+Mono:wght@400;500;600&display=swap" rel="stylesheet">
<style>
  :root{{ --ink:#0A121D; --panel:#0F1D2E; --line:#24405C; --paper:#EDE8DA; --paper-dim:#93A5B8; --brass:#C9A24B; }}
  body{{ margin:0; background:var(--ink); color:var(--paper); font-family:'IBM Plex Mono',monospace; padding:32px; }}
  h1{{ font-family:'Source Serif 4',serif; font-size:24px; margin:0 0 24px; }}
  h2{{ font-size:13px; letter-spacing:1.5px; text-transform:uppercase; color:var(--brass); margin:32px 0 12px; }}
  .stat-row{{ display:flex; gap:16px; margin-bottom:8px; }}
  .stat-card{{ background:var(--panel); border:1px solid var(--line); border-radius:8px; padding:16px 20px; }}
  .stat-card .num{{ font-size:26px; font-weight:600; color:var(--brass); }}
  .stat-card .lbl{{ font-size:10px; color:var(--paper-dim); text-transform:uppercase; letter-spacing:1px; }}
  table{{ width:100%; border-collapse:collapse; font-size:12px; background:var(--panel); border:1px solid var(--line); border-radius:8px; overflow:hidden; }}
  th{{ text-align:left; padding:10px 12px; background:rgba(201,162,75,0.08); color:var(--brass); font-size:10px; text-transform:uppercase; letter-spacing:0.8px; }}
  td{{ padding:8px 12px; border-top:1px solid var(--line); color:var(--paper-dim); max-width:280px; overflow:hidden; text-overflow:ellipsis; white-space:nowrap; }}
  td.wrap{{ white-space:normal; max-width:none; }}
  tr:hover td{{ color:var(--paper); }}
</style></head>
<body>
  <h1>Admin — Search Activity</h1>

  <div class="stat-row">
    <div class="stat-card"><div class="num">{stats['total_searches']}</div><div class="lbl">Total Searches</div></div>
    <div class="stat-card"><div class="num">{stats['deep_research_cache_entries']}</div><div class="lbl">Cached Deep Research Results</div></div>
    <div class="stat-card"><div class="num">{len(feedback)}</div><div class="lbl">Feedback Messages</div></div>
  </div>

  <h2>By Endpoint</h2>
  <table><tr><th>Endpoint</th><th>Count</th></tr>{endpoint_rows}</table>

  <h2>Top Searched Categories</h2>
  <table><tr><th>Category</th><th>Count</th></tr>{category_rows}</table>

  <h2>User Feedback (last 100)</h2>
  <table><tr><th>Time (UTC)</th><th>Page</th><th>IP</th><th>Message</th></tr>
  {feedback_rows if feedback_rows else '<tr><td colspan="4">No feedback submitted yet.</td></tr>'}
  </table>

  <h2>Recent Searches (last 100)</h2>
  <table><tr><th>Time (UTC)</th><th>Endpoint</th><th>Query</th><th>Label</th><th>IP</th><th>Extra</th></tr>{search_rows}</table>
</body></html>"""
    return HTMLResponse(content=html)


# Serve the frontend as static files at the root
frontend_path = os.path.join(os.path.dirname(__file__), "..", "frontend")
if os.path.isdir(frontend_path):
    app.mount("/", StaticFiles(directory=frontend_path, html=True), name="frontend")
