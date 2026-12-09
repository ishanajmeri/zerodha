from app.strategies.base import Signal, Strategy
from app.strategies.drift_short import DriftLate, DriftShort
from app.strategies.momentum_long import MomentumLong
from app.strategies.noise_breakout import NoiseBreakout
from app.strategies.order_fade import OrderFade

STRATEGIES: dict[str, type[Strategy]] = {
    s.key: s for s in (DriftShort, DriftLate, MomentumLong, NoiseBreakout, OrderFade)
}


def build_strategy(key: str, **params) -> Strategy:
    if key not in STRATEGIES:
        raise KeyError(f"Unknown strategy {key!r}; choose from {sorted(STRATEGIES)}")
    return STRATEGIES[key](**params)


__all__ = ["STRATEGIES", "Signal", "Strategy", "build_strategy"]
