"""Read-only API for the breakdown scanner page."""

from datetime import date

from fastapi import APIRouter, Query

from app.config import settings
from app.db import connect

router = APIRouter(tags=["scanner"])

_COLS = """r.scan_at, r.symbol, r.passed, r.fresh, r.score, r.points, r.price, r.prev_close, r.vwap, r.rvol,
           r.or_high, r.or_low, r.spread_pct, r.stop, r.target, r.reward_risk, r.qty, r.industry, r.sector_chg_pct,
           r.market_chg_pct, r.turnover_cr, r.checks"""


@router.get("/scanner/latest")
def latest(day: date | None = Query(None, alias="date"), limit: int = Query(100, le=1000),
           min_score: float = Query(50, ge=0, le=100)):
    """The latest scan of `day` (default: the most recent scan): hits first, then the highest-scoring
    near-misses (score >= `min_score`, default 50)."""
    with connect() as conn:
        status = conn.execute("SELECT status, detail, updated_at FROM service_status WHERE service = 'scanner'"
                              ).fetchone()
        scan = conn.execute(
            "SELECT max(scan_at) AS at FROM scanner_results WHERE %(day)s::date IS NULL OR session_date = %(day)s",
            {"day": day},
        ).fetchone()["at"]
        rows, counts = [], {"stocks": 0, "hits": 0}
        if scan is not None:
            counts = conn.execute(
                "SELECT count(*) AS stocks, count(*) FILTER (WHERE passed) AS hits FROM scanner_results "
                "WHERE scan_at = %s", (scan,)).fetchone()
            rows = conn.execute(
                f"""
                SELECT {_COLS} FROM scanner_results r
                WHERE r.scan_at = %(at)s AND (r.passed OR r.score >= %(min_score)s)
                ORDER BY r.passed DESC, r.score DESC NULLS LAST, r.fresh DESC, r.reward_risk DESC NULLS LAST
                LIMIT %(limit)s
                """,
                {"at": scan, "limit": limit, "min_score": min_score},
            ).fetchall()
    return {"scan_at": scan, "status": status, **counts, "rows": rows,
            "rules": {"min_score": settings.scanner_min_score, "min_rvol": settings.scanner_min_rvol,
                      "max_spread_pct": settings.scanner_max_spread_pct,
                      "min_reward_risk": settings.scanner_min_reward_risk,
                      "opening_range_minutes": settings.scanner_opening_range_minutes}}


@router.get("/scanner/hits")
def hits(day: date | None = Query(None, alias="date")):
    """Every stock that was a hit on `day` (default: the latest scanned day): when it first and last
    qualified, how many scans it passed, and its first hit's levels."""
    with connect() as conn:
        day = day or conn.execute("SELECT max(session_date) AS d FROM scanner_results").fetchone()["d"]
        if day is None:
            return {"date": None, "rows": []}
        rows = conn.execute(
            f"""
            SELECT DISTINCT ON (r.symbol) {_COLS}, s.first_at, s.last_at, s.scans
            FROM scanner_results r
            JOIN (SELECT symbol, min(scan_at) AS first_at, max(scan_at) AS last_at, count(*) AS scans
                  FROM scanner_results WHERE session_date = %(day)s AND passed GROUP BY symbol) s
              ON s.symbol = r.symbol AND s.first_at = r.scan_at
            ORDER BY r.symbol
            """,
            {"day": day},
        ).fetchall()
    return {"date": day, "rows": sorted(rows, key=lambda r: r["first_at"])}
