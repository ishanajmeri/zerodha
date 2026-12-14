import html
import logging
from contextlib import asynccontextmanager

from fastapi import FastAPI, HTTPException
from fastapi.responses import HTMLResponse, RedirectResponse
from kiteconnect import exceptions as kite_exc

from app.api_paper import router as dashboard_router
from app.api_paper import warm_day_ranges
from app.api_scanner import router as scanner_router
from app.config import settings
from app.db import connect
from app.kite import auth
from app.kite.client import KiteNotConfigured, ReadOnlyKite
from app.migrate import run_migrations

log = logging.getLogger(__name__)


@asynccontextmanager
async def lifespan(_app: FastAPI):
    logging.basicConfig(level=settings.log_level)
    applied = run_migrations()
    if applied:
        log.info("Applied migrations: %s", applied)
    warm_day_ranges()
    yield


app = FastAPI(
    title="Zerodha Intraday Bot API",
    version="0.4.0",
    description="V1 research and paper-trading service. Live execution is disabled.",
    lifespan=lifespan,
)
app.include_router(dashboard_router)
app.include_router(scanner_router)


@app.get("/health", tags=["operations"])
def health():
    return {
        "status": "ok",
        "service": "trading-bot-api",
        "execution_mode": settings.execution_mode,
        "live_trading_enabled": settings.live_trading_enabled,
    }


@app.get("/config/safety", tags=["operations"])
def safety_config():
    # Only non-secret safety settings are exposed.
    return {
        "execution_mode": settings.execution_mode,
        "live_trading_enabled": settings.live_trading_enabled,
        "allow_short_selling": settings.allow_short_selling,
        "starting_capital_inr": settings.starting_capital_inr,
        "risk_per_trade_inr": settings.risk_per_trade_inr,
        "max_risk_per_trade_inr": settings.max_risk_per_trade_inr,
        "max_daily_loss_inr": settings.max_daily_loss_inr,
        "max_trades_per_day": settings.max_trades_per_day,
        "min_trades_target": settings.min_trades_target,
        "max_open_positions": settings.max_open_positions,
    }


@app.get("/auth/kite/login", tags=["kite"])
def kite_login():
    try:
        return RedirectResponse(auth.build_login_url(ReadOnlyKite()))
    except KiteNotConfigured as e:
        raise HTTPException(status_code=503, detail=str(e))


@app.get("/auth/kite/callback", tags=["kite"], response_class=HTMLResponse)
def kite_callback(status: str | None = None, request_token: str | None = None, state: str | None = None):
    if status != "success" or not request_token:
        raise HTTPException(status_code=400, detail="Kite login was not successful")
    try:
        session = auth.complete_login(ReadOnlyKite(), request_token, state)
    except auth.LoginError as e:
        raise HTTPException(status_code=400, detail=str(e))
    except kite_exc.KiteException as e:
        raise HTTPException(status_code=502, detail=f"Kite rejected the login: {e}")
    return (
        f"<p>Logged in to Kite as <b>{html.escape(session['user_id'])}</b>. "
        f"Session valid until {session['expires_at']:%Y-%m-%d %H:%M %Z}. You can close this tab.</p>"
    )


@app.get("/auth/kite/status", tags=["kite"])
def kite_status():
    session = auth.current_session()
    return {
        "configured": settings.kite_configured,
        "logged_in": session is not None,
        "user_id": session["user_id"] if session else None,
        "expires_at": session["expires_at"] if session else None,
    }


@app.get("/data/status", tags=["data"])
def data_status():
    with connect() as conn:
        instruments = conn.execute(
            "SELECT count(*) FILTER (WHERE is_active) AS active, max(last_synced_at) AS last_synced_at FROM instruments"
        ).fetchone()
        candles = conn.execute(
            """
            SELECT s.timeframe, count(*) AS symbols, sum(s.rows_ingested) AS rows_ingested,
                   min(s.earliest_candle) AS earliest, max(s.latest_candle) AS latest
            FROM candle_ingestion_state s GROUP BY s.timeframe ORDER BY s.timeframe
            """
        ).fetchall()
    return {"instruments": instruments, "candles": candles}
