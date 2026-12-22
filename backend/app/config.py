from datetime import date
from typing import Literal

from pydantic import Field, SecretStr, model_validator
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    # env_parse_none_str: an env var set to "none" means None, so a second trader can switch off a filter .env sets.
    model_config = SettingsConfigDict(env_file=".env", extra="ignore", env_parse_none_str="none")

    app_env: str = "development"
    log_level: str = "INFO"
    database_url: str = "postgresql+psycopg://trading:trading_dev_only@localhost:5432/trading_bot"

    execution_mode: Literal["paper", "live"] = "paper"
    live_trading_enabled: bool = False
    allow_short_selling: bool = True

    starting_capital_inr: float = Field(default=20_000, gt=0)
    risk_per_trade_inr: float = Field(default=50, gt=0)
    max_risk_per_trade_inr: float = Field(default=100, gt=0)
    max_daily_loss_inr: float = Field(default=200, gt=0)
    # Intraday (MIS) leverage. STARTING_CAPITAL_INR, RISK_PER_TRADE_INR and MAX_DAILY_LOSS_INR are written for 1x and
    # all three are multiplied by this (5 = positions up to 5x the pot, 5x the rupee risk and loss limit). Each entry
    # is also capped at that stock's own Zerodha MIS leverage from the day's stock pool (no pool row = 1x).
    trading_leverage: float = Field(default=1.0, ge=1, le=5)
    max_trades_per_day: int = Field(default=1, ge=1, le=20)
    min_trades_target: int = Field(default=3, ge=0, le=20)
    max_open_positions: int = Field(default=2, ge=1, le=10)
    # Skip an entry that other positions' capital would cut below this share of its full size (0 = never skip).
    min_position_fraction: float = Field(default=0.5, ge=0, le=1)

    market_timezone: str = "Asia/Kolkata"
    market_open: str = "09:15"
    no_new_entries_after: str = "14:45"
    exit_warning_at: str = "14:45"  # dashboard warning if anything is still open
    force_exit_by: str = "14:50"

    # Kite Connect (read-only in V1). The secret never leaves the backend.
    kite_api_key: str | None = None
    kite_api_secret: SecretStr | None = None
    kite_redirect_url: str = "http://127.0.0.1:8000/auth/kite/callback"
    # Kite allows 3 historical-data requests/second; stay under it.
    kite_historical_min_interval_seconds: float = Field(default=0.4, ge=0.34)

    # Paper trader (milestone 4)
    # Name this trader reports under (service_status, system events). A second trader process running another
    # strategy needs its own name, e.g. "trader-noise".
    trader_name: str = "trader"
    # Only one trader builds the day's stock pool; the others wait for it (TRADING_BUILDS_POOL=false).
    trading_builds_pool: bool = True
    trading_strategy: str = "drift_short"
    trading_strategy_params: str = "{}"  # JSON object of strategy parameters
    # Comma-separated strategy keys whose traders lend this one their capital: no new entry on a day when every
    # one of them has already opened a position (e.g. drift_late borrowing drift_short's).
    # "a|b" is one lender's capital used by either trader: in use once either has opened a position.
    trading_share_capital_with: str = ""
    # With TRADING_SHARE_CAPITAL_WITH: size an entry on the capital of every lender that is idle, not just one.
    # Each lender is taken to own STARTING_CAPITAL_INR, so with two idle lenders the capital and the risk per
    # trade both double. It only uses capital that would sit unused that day (TRADING_LEVERAGE applies on top).
    trading_pool_idle_capital: bool = False
    # Hold an approved entry this many seconds after its signal bar closes before it may fill. For a trader that
    # gives way to another one entering at the same time (drift_short to order_fade at 09:20): the other trader's
    # entry is on record by then, and the capital check at the fill sees it.
    trading_entry_delay_seconds: float = Field(default=0, ge=0, le=120)
    # Compounding: size each day's entries on what the whole account is worth at the start of that day, instead of
    # on a fixed STARTING_CAPITAL_INR. Equity = TRADING_ACCOUNT_CAPITAL_INR + net P&L of every closed live trade by
    # TRADING_ACCOUNT_STRATEGIES from TRADING_COMPOUND_SINCE up to yesterday. Capital and risk per trade (this
    # trader's STARTING_CAPITAL_INR / RISK_PER_TRADE_INR) are both multiplied by equity / TRADING_ACCOUNT_SIZED_FOR_INR,
    # so losses shrink the sizes too. Unset TRADING_COMPOUND_SINCE = fixed capital. TRADING_LEVERAGE applies on top.
    trading_compound_since: date | None = None
    trading_account_capital_inr: float = Field(default=0, ge=0)  # account equity on TRADING_COMPOUND_SINCE
    trading_account_strategies: str = ""  # comma-separated strategy keys whose trades are the account's P&L
    # The account size the traders' STARTING_CAPITAL_INR / RISK_PER_TRADE_INR are written for (₹2.5L: two ₹1.25L
    # pots). With the account starting at ₹2.25L, the first day sizes at x0.9. 0 = TRADING_ACCOUNT_CAPITAL_INR.
    trading_account_sized_for_inr: float = Field(default=0, ge=0)
    trading_symbols: str = ""  # comma-separated NSE symbols
    # "symbols" = trade TRADING_SYMBOLS; "liquid" = the daily pool of every liquid stock on Zerodha's MIS list,
    # rebuilt before each open. The pool needs the screener on (TRADING_IN_PLAY_TOP > 0).
    trading_universe: Literal["symbols", "liquid"] = "symbols"
    trading_timeframe: Literal["3m", "5m", "15m"] = "5m"
    trading_warmup_days: int = Field(default=15, ge=3, le=60)
    # Stocks-in-play screener: 0 = trade every symbol in TRADING_SYMBOLS; N = only the day's top N.
    trading_in_play_top: int = Field(default=0, ge=0, le=50)
    trading_in_play_bar: int = Field(default=1, ge=1, le=74)  # select once this many bars have closed
    trading_in_play_min_rvol: float = Field(default=1.5, ge=0)
    trading_in_play_min_gap_pct: float = Field(default=0.0, ge=0)
    trading_in_play_rank: Literal["rvol", "gap", "rvol_x_gap", "drift", "noise"] = "rvol"
    trading_in_play_max_drift_pct: float | None = None
    trading_in_play_min_signed_gap_pct: float | None = None
    trading_in_play_max_market_gap_pct: float | None = None
    # ...and skip the day when it opened below this, e.g. -0.3 = no shorts after a big market gap-down.
    trading_in_play_min_market_gap_pct: float | None = None
    # Data-only market index for the market-gap filter (subscribed and loaded, never traded), e.g. "NIFTY 50".
    trading_market_symbol: str | None = None
    trading_in_play_min_turnover_cr: float | None = None
    trading_in_play_min_price: float | None = None
    trading_in_play_max_price: float | None = None
    trading_in_play_min_sessions: int | None = None
    trading_in_play_exclude: str = ""  # comma-separated symbols the screener never picks (e.g. index ETFs)
    # rank "noise" only: the breakout's distance beyond its band (sigmas), its close beyond VWAP (%) and the open's
    # gap in its direction (%) must exceed these.
    trading_in_play_min_noise_strength: float | None = None
    trading_in_play_min_vwap_ext_pct: float | None = None
    trading_in_play_min_trend_gap_pct: float | None = None
    # Close vs VWAP (%) at most.
    trading_in_play_max_vwap_ext_pct: float | None = None
    # drift_short: close vs the previous close (%) at most.
    trading_in_play_max_change_pct: float | None = None
    # drift_late: only stocks whose selection bar is red (close below its open); others give the slot to the next.
    trading_in_play_require_red_bar: bool = False
    # momentum_long: close vs the day's open (%) within these, position in the day's range (0-1) and close vs
    # VWAP (%) at least these.
    trading_in_play_min_day_return_pct: float | None = None
    trading_in_play_max_day_return_pct: float | None = None
    trading_in_play_min_range_pos: float | None = None
    trading_in_play_min_close_vwap_pct: float | None = None
    # The market (TRADING_MARKET_SYMBOL) at most this % from its open at the selection bar (drift_late: 0).
    trading_in_play_max_market_day_return_pct: float | None = None
    # The stock pool's checks. Unset = the TRADING_IN_PLAY_ ones. Set them looser when several traders share the
    # pool: each screener still applies its own TRADING_IN_PLAY_ checks when it picks the day's stocks.
    pool_min_turnover_cr: float | None = None
    pool_min_price: float | None = None
    pool_max_price: float | None = None
    pool_min_sessions: int | None = None
    stale_data_seconds: int = Field(default=90, ge=10)
    # Breakdown scanner (app.scanner): every liquid MIS stock, scanned every 5 minutes from 09:30.
    # It uses the TRADING_IN_PLAY_MIN_TURNOVER_CR / _MIN_PRICE / _MAX_PRICE / _MIN_SESSIONS checks for its pool.
    scanner_min_score: float = Field(default=70, ge=0, le=100)  # bearish score out of 100 (app.scanner.rules)
    scanner_min_rvol: float = Field(default=1.5, ge=0)  # reported check; the score scales 1x-3x
    scanner_max_spread_pct: float = Field(default=0.10, gt=0)  # preferred, not required
    scanner_min_reward_risk: float = Field(default=1.5, gt=0)
    scanner_opening_range_minutes: int = Field(default=15, ge=5, le=60)

    @property
    def trading_symbol_list(self) -> list[str]:
        return [s.strip().upper() for s in self.trading_symbols.split(",") if s.strip()]

    @property
    def trading_account_strategies_list(self) -> list[str]:
        return [s.strip() for s in self.trading_account_strategies.split(",") if s.strip()]

    @property
    def trading_share_capital_with_list(self) -> list[str]:
        return [s.strip() for s in self.trading_share_capital_with.split(",") if s.strip()]

    @property
    def trading_in_play_exclude_list(self) -> list[str]:
        return [s.strip().upper() for s in self.trading_in_play_exclude.split(",") if s.strip()]

    @property
    def kite_configured(self) -> bool:
        return bool(self.kite_api_key and self.kite_api_secret and self.kite_api_secret.get_secret_value())

    @property
    def psycopg_dsn(self) -> str:
        # DATABASE_URL uses the SQLAlchemy dialect prefix; psycopg wants plain postgresql://.
        return self.database_url.replace("postgresql+psycopg://", "postgresql://", 1)

    @model_validator(mode="after")
    def enforce_safe_live_defaults(self):
        # V1 deliberately refuses to start in live mode. A future, separately reviewed
        # live-execution milestone must replace this guard with a deliberate gate.
        if self.execution_mode == "live" or self.live_trading_enabled:
            raise ValueError(
                "Live execution is not implemented in V1. "
                "Keep EXECUTION_MODE=paper and LIVE_TRADING_ENABLED=false."
            )
        if self.risk_per_trade_inr > self.max_risk_per_trade_inr:
            raise ValueError("RISK_PER_TRADE_INR cannot exceed MAX_RISK_PER_TRADE_INR")
        if self.trading_compound_since and not (self.trading_account_capital_inr > 0
                                                 and self.trading_account_strategies_list):
            raise ValueError("TRADING_COMPOUND_SINCE needs TRADING_ACCOUNT_CAPITAL_INR and TRADING_ACCOUNT_STRATEGIES")
        if self.min_trades_target > self.max_trades_per_day:
            raise ValueError("MIN_TRADES_TARGET cannot exceed MAX_TRADES_PER_DAY")
        return self



settings = Settings()
