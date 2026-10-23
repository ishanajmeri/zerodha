"""Risk rules shared by the backtester and the paper/live session.

Keeping one implementation means a strategy is judged in research under exactly
the limits it will trade under.
"""

import math
from dataclasses import asdict, dataclass
from datetime import time

from app.config import settings


def _hhmm(value: str) -> time:
    h, m = value.split(":")
    return time(int(h), int(m))


@dataclass(frozen=True)
class RiskConfig:
    capital: float = 20_000
    risk_per_trade: float = 50
    max_trades_per_day: int = 5
    max_open_positions: int = 2
    max_daily_loss: float = 200
    leverage: float = 1.0  # 1.0 = no intraday margin; raise only after checking Zerodha MIS margins
    allow_shorts: bool = False  # research flag; live shorts also need per-instrument eligibility
    no_new_entries_after: time = time(14, 45)
    exit_warning_at: time = time(14, 45)
    force_exit_by: time = time(14, 50)

    @classmethod
    def from_settings(cls, **overrides) -> "RiskConfig":
        base = cls(
            capital=settings.starting_capital_inr,
            risk_per_trade=settings.risk_per_trade_inr,
            max_trades_per_day=settings.max_trades_per_day,
            max_open_positions=settings.max_open_positions,
            max_daily_loss=settings.max_daily_loss_inr,
            no_new_entries_after=_hhmm(settings.no_new_entries_after),
            exit_warning_at=_hhmm(settings.exit_warning_at),
            force_exit_by=_hhmm(settings.force_exit_by),
        )
        return cls(**{**asdict(base), **overrides})


def entry_block_reason(
    risk: RiskConfig, now: time, day_trades: int, day_net: float, open_positions: int
) -> str | None:
    if now >= risk.no_new_entries_after:
        return "after_entry_cutoff"
    if day_net <= -risk.max_daily_loss:
        return "daily_loss_limit"
    if day_trades >= risk.max_trades_per_day:
        return "max_trades_per_day"
    if open_positions >= risk.max_open_positions:
        return "max_open_positions"
    return None


def position_size(risk: RiskConfig, side: str, price: float, stop: float, notional_in_use: float):
    """Return (qty, risk_per_share) or (0, reason) when no position can be taken."""
    risk_ps = price - stop if side == "long" else stop - price
    if risk_ps <= 0:
        return 0, "opened_through_stop"
    qty = math.floor(risk.risk_per_trade / risk_ps)
    qty = min(qty, math.floor(max(risk.capital * risk.leverage - notional_in_use, 0) / price))
    if qty < 1:
        return 0, "size_below_one_share"
    return qty, risk_ps
