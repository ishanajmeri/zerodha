from app.strategies.base import Signal, Strategy
from app.strategies.drift_short import DriftShort

STRATEGIES: dict[str, type[Strategy]] = {
    s.key: s for s in (DriftShort,)
}


def build_strategy(key: str, **params) -> Strategy:
    if key not in STRATEGIES:
        raise KeyError(f"Unknown strategy {key!r}; choose from {sorted(STRATEGIES)}")
    return STRATEGIES[key](**params)


__all__ = ["STRATEGIES", "Signal", "Strategy", "build_strategy"]
