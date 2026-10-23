"""Kite login flow and access-token storage.

Flow: /auth/kite/login redirects to Kite with a one-time `state` (sent through
Kite's redirect_params). Kite redirects back to KITE_REDIRECT_URL with a
request_token, which we exchange for an access token using the API secret.
"""

import secrets
import time
from datetime import datetime, timezone
from urllib.parse import quote

from app.db import connect
from app.kite.client import ReadOnlyKite
from app.market.calendar import IST, kite_token_expiry

_STATE_TTL_SECONDS = 600
# Single-user local service, so pending login states can live in memory.
_pending_states: dict[str, float] = {}


class LoginError(RuntimeError):
    pass


def build_login_url(kite: ReadOnlyKite) -> str:
    now = time.monotonic()
    for s, created in list(_pending_states.items()):
        if now - created > _STATE_TTL_SECONDS:
            del _pending_states[s]
    state = secrets.token_urlsafe(24)
    _pending_states[state] = now
    return f"{kite.login_url()}&redirect_params={quote(f'state={state}', safe='')}"


def consume_state(state: str | None) -> None:
    created = _pending_states.pop(state or "", None)
    if created is None or time.monotonic() - created > _STATE_TTL_SECONDS:
        raise LoginError("Login state is missing or expired; start again from /auth/kite/login")


def complete_login(kite: ReadOnlyKite, request_token: str, state: str | None) -> dict:
    consume_state(state)
    data = kite.generate_session(request_token)
    login_time = data.get("login_time") or datetime.now(timezone.utc)
    if login_time.tzinfo is None:
        # The SDK returns naive IST datetimes.
        login_time = login_time.replace(tzinfo=IST)
    expires_at = kite_token_expiry(login_time)
    with connect() as conn:
        conn.execute(
            """
            INSERT INTO broker_sessions (broker, user_id, user_name, access_token, login_time, expires_at)
            VALUES ('kite', %s, %s, %s, %s, %s)
            """,
            (data["user_id"], data.get("user_name"), data["access_token"], login_time, expires_at),
        )
    return {"user_id": data["user_id"], "user_name": data.get("user_name"), "expires_at": expires_at}


def current_session() -> dict | None:
    """Latest unexpired session, including the access token. Never return this from the API."""
    with connect() as conn:
        return conn.execute(
            """
            SELECT user_id, user_name, access_token, login_time, expires_at
            FROM broker_sessions
            WHERE broker = 'kite' AND invalidated_at IS NULL AND expires_at > now()
            ORDER BY created_at DESC
            LIMIT 1
            """
        ).fetchone()


def authenticated_client() -> ReadOnlyKite:
    session = current_session()
    if session is None:
        raise LoginError("No valid Kite session; log in at http://127.0.0.1:8000/auth/kite/login")
    return ReadOnlyKite(access_token=session["access_token"])
