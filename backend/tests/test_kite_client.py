from urllib.parse import parse_qs, urlparse

import pytest

from app.kite import auth
from app.kite.client import ReadOnlyKite
from app.kite.instruments import select_cash_equities


class FakeSdk:
    def login_url(self):
        return "https://kite.zerodha.com/connect/login?api_key=abc&v=3"

    def place_order(self, *a, **k):  # must never be reachable through ReadOnlyKite
        raise AssertionError("order API reached")


def test_read_only_client_exposes_no_order_methods():
    kite = ReadOnlyKite(sdk=FakeSdk())
    public = {m for m in dir(kite) if not m.startswith("_")} - {"ALLOWED"}
    assert public == ReadOnlyKite.ALLOWED
    assert not hasattr(kite, "place_order")


def test_login_url_carries_one_time_state():
    url = auth.build_login_url(ReadOnlyKite(sdk=FakeSdk()))
    qs = parse_qs(urlparse(url).query)
    assert qs["api_key"] == ["abc"]
    state = parse_qs(qs["redirect_params"][0])["state"][0]
    auth.consume_state(state)
    with pytest.raises(auth.LoginError):
        auth.consume_state(state)  # replay rejected


def test_unknown_state_is_rejected():
    with pytest.raises(auth.LoginError):
        auth.consume_state("forged")
    with pytest.raises(auth.LoginError):
        auth.consume_state(None)


def test_select_cash_equities_keeps_eq_series_only():
    base = {"exchange": "NSE", "segment": "NSE", "instrument_type": "EQ", "lot_size": 1, "tick_size": 0.05}
    rows = [
        {**base, "tradingsymbol": "RELIANCE", "instrument_token": 738561, "name": "RELIANCE INDUSTRIES"},
        {**base, "tradingsymbol": "BAJAJ-AUTO", "instrument_token": 4267265, "name": "BAJAJ AUTO"},
        {**base, "tradingsymbol": "XYZ-BE", "instrument_token": 1},
        {**base, "tradingsymbol": "ABC-SM", "instrument_token": 2},
        {**base, "tradingsymbol": "NIFTY 50", "segment": "INDICES", "instrument_type": "EQ", "instrument_token": 3},
        {**base, "tradingsymbol": "SOMEFUT", "instrument_type": "FUT", "instrument_token": 4},
    ]
    assert [r["tradingsymbol"] for r in select_cash_equities(rows)] == ["RELIANCE", "BAJAJ-AUTO"]
