"""Read-only facade over the Kite Connect SDK.

The rest of the app talks to Kite only through ReadOnlyKite. It exposes data and
session calls and nothing that can place, modify or cancel orders, so a bug in
strategy or data code cannot reach the order APIs. The future live executor will
get its own, separately gated client.
"""

from datetime import datetime
from typing import Any

from kiteconnect import KiteConnect

from app.config import settings


class KiteNotConfigured(RuntimeError):
    pass


class ReadOnlyKite:
    ALLOWED = frozenset({"login_url", "generate_session", "profile", "instruments", "historical_data"})

    def __init__(self, access_token: str | None = None, sdk: Any = None):
        if sdk is None:
            if not settings.kite_configured:
                raise KiteNotConfigured("Set KITE_API_KEY and KITE_API_SECRET in .env")
            sdk = KiteConnect(api_key=settings.kite_api_key)
            if access_token:
                sdk.set_access_token(access_token)
        self._sdk = sdk

    def login_url(self) -> str:
        return self._sdk.login_url()

    def generate_session(self, request_token: str) -> dict:
        secret = settings.kite_api_secret.get_secret_value() if settings.kite_api_secret else ""
        return self._sdk.generate_session(request_token, api_secret=secret)

    def profile(self) -> dict:
        return self._sdk.profile()

    def instruments(self, exchange: str = "NSE") -> list[dict]:
        return self._sdk.instruments(exchange)

    def historical_data(
        self, instrument_token: int, from_date: datetime, to_date: datetime, interval: str
    ) -> list[dict]:
        return self._sdk.historical_data(instrument_token, from_date, to_date, interval)
