// Human-readable text for the reason codes the backend stores (signals.decision_reason, trades.exit_reason,
// risk_events.rule_key). Unknown codes fall back to the code with underscores as spaces.

const REASONS: Record<string, string> = {
  // entry rejections (signals.decision_reason)
  after_entry_cutoff: "After the entry cutoff",
  daily_loss_limit: "Daily loss limit reached",
  max_trades_per_day: "Max trades per day already taken",
  max_open_positions: "Max open positions reached",
  opened_through_stop: "Price already through the stop",
  size_below_one_share: "Not enough capital or risk budget for one share",
  size_below_minimum: "Capital left was under half a full position",
  stale_market_data: "Market data stale",
  already_in_position: "Already in a position in this stock",
  entry_already_pending: "An entry is already pending",
  short_not_permitted: "Shorting not permitted (not on the MIS list)",
  limit_not_filled: "Limit entry not filled in time",
  no_tick_before_expiry: "No price tick before the entry expired",
  capital_in_use: "Shared capital already used by another trader today",
  price_locked: "Price stayed locked at its band limit (no counterparty) until the entry expired",
  // risk event rules
  in_play_selection: "Stock selection",
  market_data: "Market data",
  open_before_force_exit: "Force-exit warning",
  order_wins: "Order-win announcements",
  order_wins_unavailable: "Order-win announcements unavailable",
};

const EXITS: Record<string, string> = {
  target: "Target hit",
  time_exit: "Time exit (force exit)",
  strategy_exit: "Strategy exit",
  manual_exit: "Exited manually (dashboard)",
  session_end: "Session ended",
};

const STOPS: Record<string, string> = {
  initial: "Stop loss hit",
  locked_profit: "Breakeven / profit-lock stop hit",
  trailed: "Trailing stop hit",
};

export const reasonLabel = (code: string | null | undefined) =>
  code ? REASONS[code] ?? code.replaceAll("_", " ") : "";

export const exitLabel = (reason: string | null | undefined, stopKind?: string | null) => {
  if (!reason) return "";
  if (reason === "stop") return STOPS[stopKind ?? ""] ?? "Stop hit";
  return EXITS[reason] ?? reason.replaceAll("_", " ");
};
