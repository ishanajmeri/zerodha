export type Run = {
  id: string;
  kind: "live_data" | "replay";
  strategy_key: string;
  strategy_version: string;
  params: Record<string, unknown>;
  symbols: string[];
  timeframe: string;
  status: string;
  replay_date: string | null;
  started_at: string;
  ended_at: string | null;
  last_heartbeat_at: string | null;
  trades: number;
  net_pnl: string;
};

export type Position = {
  id: string;
  symbol: string;
  side: "long" | "short";
  qty: number;
  entry: string;
  stop: string;
  target: string | null;
  opened_at: string;
  last: number | null;
  unrealized: number | null;
  strategy_key: string | null;
};

export type RunStatus = {
  id: string;
  kind: string;
  status: string;
  strategy_key: string;
  params: Record<string, unknown>;
  symbols: string[];
  timeframe: string;
  started_at: string;
  ended_at: string | null;
  last_heartbeat_at: string | null;
  heartbeat_age_s: number | null;
  data_ok: boolean | null;
  feed_connected: boolean | null;
  feed_error: string | null;
  max_tick_age_s: number | null;
};

export type TraderProcess = { service?: string; status: string; detail: Record<string, any>; updated_at: string; age_s: number };

export type StrategyLimits = {
  strategy_key: string;
  capital: number;
  risk_per_trade: number;
  max_daily_loss: number;
  max_trades_per_day: number;
  max_open_positions: number;
  force_exit_by: string | null;
};

export type Overview = {
  run: null | RunStatus;
  strategy_runs: RunStatus[];
  session_date: string;
  today: { trades: number; closed: number; wins: number; net: number; gross: number; fees: number; unrealized: number };
  limits: { capital: number; max_trades_per_day: number; max_daily_loss: number; max_open_positions: number; risk_per_trade: number };
  account?: Account | null;
  open_positions: Position[];
  strategy_limits: StrategyLimits[];
  trader_process: null | TraderProcess;
  trader_processes: TraderProcess[];
  kite: { configured: boolean; logged_in: boolean; user_id: string | null; expires_at: string | null };
  market: { trading_day: boolean | null; open: boolean; now: string };
  execution_mode: string;
};

export type Trade = {
  id: string;
  run_id: string;
  session_date: string;
  symbol: string;
  side: "long" | "short";
  qty: number;
  entry_time: string;
  entry_price: string;
  exit_time: string | null;
  exit_price: string | null;
  exit_reason: string | null;
  gross_pnl: string;
  fees: string;
  slippage: string;
  net_pnl: string;
  initial_risk: string | null;
  r_multiple: string | null;
  strategy_key: string | null;
  day_range: DayRange | null;
};

export type DailyRow = { session_date: string; trades: number; wins: number; net: number; gross: number; fees: number; equity: number };

export type Account = {
  since: string; start_capital: number; sized_for: number; net: number; equity: number;
  equity_today_open: number; scale_today: number;
};

export type Performance = {
  capital: number;
  since?: string | null;
  summary: {
    trades: number; days: number; net_pnl: number; gross_pnl: number; fees: number; win_rate: number | null;
    profit_factor: number | null; avg_trade: number | null; avg_r: number | null; max_drawdown: number;
    return_pct: number; daily_sharpe: number | null; best_day: number | null; worst_day: number | null;
    long_trades: number; short_trades: number;
  };
  daily: DailyRow[];
};

export type SignalRow = {
  id: string; created_at: string; session_date: string; symbol: string; side: string; strategy_key: string;
  signal_type: string; entry_reference: string; stop_reference: string; score: string | null; status: string;
  decision_reason: string | null; rationale: Record<string, unknown>;
  // the position/trade this signal led to, when executed
  position_status: string | null; entry_price: string | null; exit_time: string | null; exit_price: string | null;
  exit_reason: string | null; net_pnl: string | null;
  stop_kind: "initial" | "locked_profit" | "trailed" | null;
};

export type RiskEvent = {
  id: number; created_at: string; session_date: string; severity: "info" | "warning" | "critical";
  rule_key: string; message: string; context: Record<string, unknown>; strategy_key: string | null;
};

export type Backtest = {
  id: string; strategy_key: string; strategy_version: string; parameters: Record<string, unknown>;
  start_date: string; end_date: string; initial_capital: string; status: string;
  metrics: Record<string, any>; created_at: string;
};

type Num = number | string | null;

export type ScanChecks = {
  below_prev_close: boolean; below_vwap: boolean; rvol: boolean; broke_or_low: boolean;
  closed_below_support: boolean; reward_risk: boolean; score: boolean; spread_ok: boolean | null;
};

export type ScanPoints = {
  vwap_prev_close: number; breakdown: number; rvol: number; sector_market: number; spread_liquidity: number;
};

export type ScanRow = {
  scan_at: string; symbol: string; passed: boolean; fresh: boolean; price: Num; prev_close: Num; vwap: Num;
  rvol: Num; or_high: Num; or_low: Num; spread_pct: Num; stop: Num; target: Num; reward_risk: Num;
  score: Num; points: ScanPoints | null; qty: number | null; industry: string | null; sector_chg_pct: Num;
  market_chg_pct: Num; turnover_cr: Num; checks: ScanChecks;
};

export type ScanLatest = {
  scan_at: string | null; stocks: number; hits: number; rows: ScanRow[];
  status: { status: string; detail: Record<string, any>; updated_at: string } | null;
  rules: { min_score: number; min_rvol: number; max_spread_pct: number; min_reward_risk: number; opening_range_minutes: number };
};

export type ScanHit = ScanRow & { first_at: string; last_at: string; scans: number };

export type LivePosition = {
  id: string;
  session_date: string;
  strategy_key: string;
  symbol: string;
  side: "long" | "short";
  qty: number;
  entry: string;
  stop: string;
  target: string | null;
  opened_at: string;
  initial_risk: string | null;
  exit_requested_at: string | null;
  exit_limit_price: number | null;
  /** null = no exit requested; "exiting" = at market (fills within seconds); "pending" = resting limit */
  exit_status: null | "exiting" | "pending";
  tick_size: number | null;
  last: number | null;
  unrealized: number | null;
  r_multiple: number | null;
  price_at: string | null;
  strategy_realized_today: number;
  day_range: DayRange | null;
};

/** Day-range estimate as of the entry (day-high-range skill): the day high for a long, the day low for a short.
 * null = not enough history (under 60 sessions) or not worked out yet. */
export type DayRange = { p50: number; p75: number; new_extreme_chance: number; sessions: number };

export type ManualExit = {
  id: string;
  symbol: string;
  side: "long" | "short";
  qty: number;
  strategy_key: string;
  entry: number;
  exit_requested_at: string;
  exit_limit_price: number | null;
  closed_at: string;
  exit_price: number | null;
  exit_reason: string | null;
  net_pnl: number | null;
  /** success = the user's exit filled; superseded = the trader closed it first (stop, target, time exit) */
  exit_status: "success" | "superseded";
};

export type LivePositions = {
  session_date: string;
  positions: LivePosition[];
  exits_today: ManualExit[];
  realized_today: Record<string, number>;
  realized_today_total: number;
};

export type SymbolCheck = { gap_pct: number | null; rvol: number | null; close: number | null; failed: string[] };

export type OrderWin = {
  symbol: string; announced_at: string | null; in_pool: boolean | null; picked: boolean; checks: SymbolCheck | null;
};

export type OrderWins = {
  session_date: string;
  status: "complete" | "unavailable" | "waiting" | "not_running";
  fetched_at: string | null;
  error: string | null;
  announced: OrderWin[];
  selection: { at: string; symbols: string[]; reason: string | null } | null;
  signal: {
    created_at: string; symbol: string; side: string; entry_reference: number | null; stop_reference: number | null;
    score: number | null; status: string; decision_reason: string | null; rationale: Record<string, unknown>;
    position_status: string | null; entry_price: number | null; exit_time: string | null; exit_price: number | null;
    exit_reason: string | null; net_pnl: number | null;
  } | null;
};
