"""
Lightweight SQLite persistence for two things:

1. Search activity logging (powers the admin dashboard) -- every
   business search, ZIP ranking request, and Deep Research call gets a
   row: timestamp, endpoint, what was searched, and a few outcome
   details (top ZIP returned, whether a Deep Research result was
   cached, etc.)

2. Deep Research result caching, per (zip, business label) -- this is
   what fixes the "coin flip" problem found in practice: the same real
   ZIP + business type got a completely different verdict (and
   different named competitors) on two separate Deep Research calls.
   Caching means a given ZIP+category combo returns the SAME answer on
   repeat views instead of re-querying Gemini and risking a
   contradictory result. This doesn't make the first answer more
   accurate, but it makes the tool's answers stable and comparable
   across a session -- a prerequisite for trusting a "ranking" at all.

SQLite chosen deliberately: zero extra dependencies (built into
Python), and file-based so both the cache and the log survive server
restarts, unlike the in-memory lru_cache used elsewhere in this app.
"""

import sqlite3
import json
import datetime
from pathlib import Path
from contextlib import contextmanager

DB_PATH = Path(__file__).parent / "analytics.db"


@contextmanager
def _conn():
    conn = sqlite3.connect(DB_PATH)
    conn.row_factory = sqlite3.Row
    try:
        yield conn
        conn.commit()
    finally:
        conn.close()


def init_db():
    with _conn() as conn:
        conn.execute("""
            CREATE TABLE IF NOT EXISTS search_log (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                timestamp TEXT NOT NULL,
                endpoint TEXT NOT NULL,
                query TEXT,
                label TEXT,
                client_ip TEXT,
                extra TEXT
            )
        """)
        conn.execute("""
            CREATE TABLE IF NOT EXISTS deep_research_cache (
                zip TEXT NOT NULL,
                label TEXT NOT NULL,
                narrative TEXT NOT NULL,
                model TEXT,
                provider TEXT,
                created_at TEXT NOT NULL,
                PRIMARY KEY (zip, label)
            )
        """)
        conn.execute("""
            CREATE TABLE IF NOT EXISTS watchlist (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                zip TEXT NOT NULL,
                catalog_key TEXT,
                label TEXT NOT NULL,
                notes TEXT,
                status TEXT NOT NULL DEFAULT 'watching',
                opportunity_score REAL,
                saved_at TEXT NOT NULL,
                updated_at TEXT NOT NULL
            )
        """)
        conn.execute("""
            CREATE TABLE IF NOT EXISTS feedback (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                timestamp TEXT NOT NULL,
                message TEXT NOT NULL,
                page_context TEXT,
                client_ip TEXT
            )
        """)


def log_search(endpoint: str, query: str = None, label: str = None, client_ip: str = None, extra: dict = None):
    with _conn() as conn:
        conn.execute(
            "INSERT INTO search_log (timestamp, endpoint, query, label, client_ip, extra) VALUES (?, ?, ?, ?, ?, ?)",
            (
                datetime.datetime.utcnow().isoformat() + "Z",
                endpoint, query, label, client_ip,
                json.dumps(extra) if extra else None,
            ),
        )


def get_recent_searches(limit: int = 200):
    with _conn() as conn:
        rows = conn.execute(
            "SELECT * FROM search_log ORDER BY id DESC LIMIT ?", (limit,)
        ).fetchall()
        return [dict(r) for r in rows]


def get_search_stats():
    with _conn() as conn:
        total = conn.execute("SELECT COUNT(*) as c FROM search_log").fetchone()["c"]
        by_endpoint = conn.execute(
            "SELECT endpoint, COUNT(*) as c FROM search_log GROUP BY endpoint ORDER BY c DESC"
        ).fetchall()
        top_categories = conn.execute(
            "SELECT query, COUNT(*) as c FROM search_log "
            "WHERE endpoint='top-zipcodes' AND query IS NOT NULL "
            "GROUP BY query ORDER BY c DESC LIMIT 10"
        ).fetchall()
        cache_size = conn.execute("SELECT COUNT(*) as c FROM deep_research_cache").fetchone()["c"]
        return {
            "total_searches": total,
            "by_endpoint": [dict(r) for r in by_endpoint],
            "top_categories": [dict(r) for r in top_categories],
            "deep_research_cache_entries": cache_size,
        }


def get_cached_deep_research(zip_code: str, label: str):
    with _conn() as conn:
        row = conn.execute(
            "SELECT * FROM deep_research_cache WHERE zip=? AND label=?", (zip_code, label)
        ).fetchone()
        return dict(row) if row else None


def set_cached_deep_research(zip_code: str, label: str, narrative: str, model: str, provider: str):
    with _conn() as conn:
        conn.execute(
            "INSERT OR REPLACE INTO deep_research_cache "
            "(zip, label, narrative, model, provider, created_at) VALUES (?, ?, ?, ?, ?, ?)",
            (zip_code, label, narrative, model, provider, datetime.datetime.utcnow().isoformat() + "Z"),
        )


# --- Watchlist / saved projects ---
# A real investor researches over days or weeks and compares candidates
# -- this app previously had no persistence for the USER's own research,
# only the admin's search log. Status values are freeform but the UI
# uses: watching, touring, negotiating, opened_thriving, opened_closed,
# passed. The two "opened_*" terminal statuses are specifically what
# feeds add_watchlist_entries_to_backtest() below -- real, user-reported
# outcomes are the only way backtest.py's accuracy check means anything;
# this is how the tool can accumulate that over time instead of relying
# on one-off manually-curated cases.

VALID_STATUSES = {"watching", "touring", "negotiating", "opened_thriving", "opened_closed", "passed"}


def add_to_watchlist(zip_code: str, label: str, catalog_key: str = None, opportunity_score: float = None, notes: str = ""):
    now = datetime.datetime.utcnow().isoformat() + "Z"
    with _conn() as conn:
        cur = conn.execute(
            "INSERT INTO watchlist (zip, catalog_key, label, notes, status, opportunity_score, saved_at, updated_at) "
            "VALUES (?, ?, ?, ?, 'watching', ?, ?, ?)",
            (zip_code, catalog_key, label, notes, opportunity_score, now, now),
        )
        return cur.lastrowid


def update_watchlist_entry(entry_id: int, notes: str = None, status: str = None):
    if status is not None and status not in VALID_STATUSES:
        raise ValueError(f"Invalid status '{status}'. Must be one of {VALID_STATUSES}")
    fields, values = [], []
    if notes is not None:
        fields.append("notes = ?")
        values.append(notes)
    if status is not None:
        fields.append("status = ?")
        values.append(status)
    if not fields:
        return
    fields.append("updated_at = ?")
    values.append(datetime.datetime.utcnow().isoformat() + "Z")
    values.append(entry_id)
    with _conn() as conn:
        conn.execute(f"UPDATE watchlist SET {', '.join(fields)} WHERE id = ?", values)


def delete_from_watchlist(entry_id: int):
    with _conn() as conn:
        conn.execute("DELETE FROM watchlist WHERE id = ?", (entry_id,))


def get_watchlist():
    with _conn() as conn:
        rows = conn.execute("SELECT * FROM watchlist ORDER BY saved_at DESC").fetchall()
        return [dict(r) for r in rows]


def export_watchlist_to_backtest_csv() -> str:
    """
    Converts watchlist entries with a terminal outcome (opened_thriving /
    opened_closed) into backtest.py's expected CSV format -- this is the
    real feedback loop: as users report what actually happened at
    locations they researched here, that becomes real ground truth for
    measuring this app's own accuracy, instead of relying only on
    manually-curated historical cases.
    """
    import csv
    import io
    rows = get_watchlist()
    outcome_map = {"opened_thriving": "thrived", "opened_closed": "closed"}
    buf = io.StringIO()
    writer = csv.writer(buf)
    writer.writerow(["zip", "business_search_query", "outcome", "business_name", "source_url", "notes"])
    count = 0
    for r in rows:
        if r["status"] in outcome_map:
            writer.writerow([
                r["zip"], r["label"], outcome_map[r["status"]],
                f"(watchlist entry #{r['id']})", "(user-reported, no external source)", r["notes"] or "",
            ])
            count += 1
    return buf.getvalue(), count


# --- Feedback ---
# Freeform user feedback, submitted from the bottom of the app. Public
# to submit (no auth needed to leave feedback), but only visible to the
# admin via /admin or /api/admin/feedback -- same access-control pattern
# as the search log.

def add_feedback(message: str, page_context: str = None, client_ip: str = None):
    with _conn() as conn:
        conn.execute(
            "INSERT INTO feedback (timestamp, message, page_context, client_ip) VALUES (?, ?, ?, ?)",
            (datetime.datetime.utcnow().isoformat() + "Z", message, page_context, client_ip),
        )


def get_feedback(limit: int = 200):
    with _conn() as conn:
        rows = conn.execute(
            "SELECT * FROM feedback ORDER BY id DESC LIMIT ?", (limit,)
        ).fetchall()
        return [dict(r) for r in rows]


init_db()
