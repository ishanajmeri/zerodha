from datetime import date

import pandas as pd
import pytest

from app.market.pool import fo_underlyings, parse_mis_page, pool_reasons, pool_stats
from app.research.indicators import add_features
from app.research.universe import InPlayFilter, select_in_play
from tests.bars import make_bars, random_walk

MIS_HTML = """
<tbody>
  <tr data-scrip="RELIANCE" data-id="1216" id="entry-1216"
      data-mis_margin="20"
      data-mis_multiplier="5"
      data-co_margin="20"
      data-co_multiplier="5">
    <td class="scrip border-right">RELIANCE</td>
  </tr>
  <tr data-scrip="M&M" data-id="900" id="entry-900"
      data-mis_margin="22.5"
      data-mis_multiplier="4.44">
  </tr>
</tbody>
"""


def test_mis_page_gives_symbol_and_leverage():
    assert parse_mis_page(MIS_HTML) == {"RELIANCE": 5.0, "M&M": 4.44}


def test_fo_underlyings_come_from_stock_futures_only():
    rows = [
        {"segment": "NFO-FUT", "instrument_type": "FUT", "name": "RELIANCE"},
        {"segment": "NFO-FUT", "instrument_type": "FUT", "name": "RELIANCE"},  # next expiry
        {"segment": "NFO-FUT", "instrument_type": "FUT", "name": "NIFTY"},  # index; dropped against equities
        {"segment": "NFO-OPT", "instrument_type": "CE", "name": "IDEA"},
    ]
    assert fo_underlyings(rows) == {"RELIANCE", "NIFTY"}


def test_pool_stats_match_the_screens_features():
    bars = random_walk("X", date(2026, 8, 3), date(2026, 9, 30), seed=5)
    day = sorted(bars["session_date"].unique())[-1]
    f = add_features(bars)
    first_bar = f[f["session_date"] == day].iloc[0]
    st = pool_stats(bars, day).loc["X"]
    assert st["prev_close"] == pytest.approx(first_bar["prev_close"])
    assert st["turnover_cr"] == pytest.approx(first_bar["turnover_cr"])
    assert st["sessions_before"] == first_bar["sessions_before"]


def test_pool_reasons():
    flt = InPlayFilter(min_turnover_cr=30, min_price=50, max_price=5000, min_sessions=25)
    ok = {"prev_close": 400.0, "turnover_cr": 80.0, "sessions_before": 30}
    assert pool_reasons(ok, flt) == []
    assert pool_reasons({**ok, "prev_close": 30.0}, flt) == ["price_below_min"]
    assert pool_reasons({**ok, "prev_close": 9000.0, "turnover_cr": 5.0}, flt) == ["price_above_max",
                                                                                   "turnover_below_min"]
    assert pool_reasons({**ok, "turnover_cr": float("nan"), "sessions_before": 4}, flt) == [
        "turnover_below_min", "short_history"]
    assert pool_reasons(None, flt) == ["no_candles"]


def _days(symbol, price, n=6):
    from app.market.calendar import trading_days

    return pd.concat([make_bars(symbol, [(price, price * 1.002, price * 0.998, price, 1000)] * 75, d)
                      for d in trading_days(date(2026, 9, 21), date(2026, 10, 5))[:n]], ignore_index=True)


def test_screen_applies_price_band_and_history_point_in_time():
    frame = pd.concat([add_features(_days("CHEAP", 20.0)), add_features(_days("OK", 400.0)),
                       add_features(_days("DEAR", 9000.0))])
    flt = InPlayFilter(top_n=5, min_rvol=0, rank_by="gap", min_price=50, max_price=5000)
    sel = select_in_play(frame, flt)
    assert set(sel[max(sel)]) == {"OK"}
    # With a 3-session history requirement the first three sessions select nothing.
    sel = select_in_play(frame, InPlayFilter(top_n=5, min_rvol=0, rank_by="gap", min_sessions=3))
    assert min(sel) == sorted(frame["session_date"].unique())[3]
