-- Initial V1 schema. PostgreSQL timestamps are stored as timestamptz.
-- Market timestamps should be converted to Asia/Kolkata at service boundaries.

CREATE TABLE IF NOT EXISTS instruments (
    id BIGSERIAL PRIMARY KEY,
    exchange TEXT NOT NULL DEFAULT 'NSE',
    tradingsymbol TEXT NOT NULL,
    instrument_token BIGINT NOT NULL,
    instrument_type TEXT NOT NULL DEFAULT 'EQ',
    lot_size INTEGER NOT NULL DEFAULT 1 CHECK (lot_size > 0),
    tick_size NUMERIC(12, 6) NOT NULL DEFAULT 0.05 CHECK (tick_size > 0),
    is_active BOOLEAN NOT NULL DEFAULT TRUE,
    intraday_short_eligible BOOLEAN NOT NULL DEFAULT FALSE,
    eligibility_checked_at TIMESTAMPTZ,
    source TEXT NOT NULL DEFAULT 'kite_instruments',
    created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    updated_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    UNIQUE (exchange, tradingsymbol),
    UNIQUE (exchange, instrument_token)
);

CREATE TABLE IF NOT EXISTS candles (
    id BIGSERIAL PRIMARY KEY,
    instrument_id BIGINT NOT NULL REFERENCES instruments(id),
    timeframe TEXT NOT NULL CHECK (timeframe IN ('1m', '3m', '5m', '15m', '1d')),
    candle_start TIMESTAMPTZ NOT NULL,
    open NUMERIC(14, 4) NOT NULL CHECK (open > 0),
    high NUMERIC(14, 4) NOT NULL CHECK (high > 0),
    low NUMERIC(14, 4) NOT NULL CHECK (low > 0),
    close NUMERIC(14, 4) NOT NULL CHECK (close > 0),
    volume BIGINT NOT NULL DEFAULT 0 CHECK (volume >= 0),
    source TEXT NOT NULL CHECK (source IN ('historical', 'websocket', 'paper_replay')),
    is_complete BOOLEAN NOT NULL DEFAULT FALSE,
    created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    CHECK (high >= GREATEST(open, close, low)),
    CHECK (low <= LEAST(open, close, high)),
    UNIQUE (instrument_id, timeframe, candle_start)
);
CREATE INDEX IF NOT EXISTS idx_candles_lookup
    ON candles (instrument_id, timeframe, candle_start DESC);

CREATE TABLE IF NOT EXISTS strategy_configs (
    id BIGSERIAL PRIMARY KEY,
    strategy_key TEXT NOT NULL,
    version TEXT NOT NULL,
    config JSONB NOT NULL DEFAULT '{}'::jsonb,
    enabled BOOLEAN NOT NULL DEFAULT FALSE,
    created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    UNIQUE (strategy_key, version)
);

CREATE TABLE IF NOT EXISTS signals (
    id UUID PRIMARY KEY,
    instrument_id BIGINT NOT NULL REFERENCES instruments(id),
    strategy_key TEXT NOT NULL,
    strategy_version TEXT NOT NULL,
    session_date DATE NOT NULL,
    side TEXT NOT NULL CHECK (side IN ('long', 'short')),
    signal_type TEXT NOT NULL,
    timeframe TEXT NOT NULL,
    entry_reference NUMERIC(14, 4) NOT NULL CHECK (entry_reference > 0),
    stop_reference NUMERIC(14, 4) NOT NULL CHECK (stop_reference > 0),
    target_reference NUMERIC(14, 4),
    score NUMERIC(8, 4),
    rationale JSONB NOT NULL DEFAULT '{}'::jsonb,
    status TEXT NOT NULL DEFAULT 'candidate'
        CHECK (status IN ('candidate', 'approved', 'rejected', 'expired', 'executed')),
    created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    expires_at TIMESTAMPTZ
);
CREATE INDEX IF NOT EXISTS idx_signals_session_status
    ON signals (session_date, status, created_at DESC);

CREATE TABLE IF NOT EXISTS orders (
    id UUID PRIMARY KEY,
    signal_id UUID REFERENCES signals(id),
    instrument_id BIGINT NOT NULL REFERENCES instruments(id),
    mode TEXT NOT NULL DEFAULT 'paper' CHECK (mode IN ('paper', 'live')),
    side TEXT NOT NULL CHECK (side IN ('buy', 'sell')),
    position_side TEXT NOT NULL CHECK (position_side IN ('long', 'short')),
    order_type TEXT NOT NULL CHECK (order_type IN ('market', 'limit', 'stop', 'stop_limit')),
    quantity INTEGER NOT NULL CHECK (quantity > 0),
    limit_price NUMERIC(14, 4),
    trigger_price NUMERIC(14, 4),
    status TEXT NOT NULL DEFAULT 'created'
        CHECK (status IN ('created', 'submitted', 'open', 'partial', 'filled', 'cancelled', 'rejected', 'unknown')),
    broker_order_id TEXT,
    idempotency_key TEXT NOT NULL UNIQUE,
    requested_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    updated_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    metadata JSONB NOT NULL DEFAULT '{}'::jsonb
);
CREATE INDEX IF NOT EXISTS idx_orders_status_requested
    ON orders (status, requested_at DESC);

CREATE TABLE IF NOT EXISTS order_events (
    id BIGSERIAL PRIMARY KEY,
    order_id UUID NOT NULL REFERENCES orders(id),
    event_type TEXT NOT NULL,
    event_time TIMESTAMPTZ NOT NULL DEFAULT now(),
    payload JSONB NOT NULL DEFAULT '{}'::jsonb
);
CREATE INDEX IF NOT EXISTS idx_order_events_order_time
    ON order_events (order_id, event_time);

CREATE TABLE IF NOT EXISTS positions (
    id UUID PRIMARY KEY,
    instrument_id BIGINT NOT NULL REFERENCES instruments(id),
    session_date DATE NOT NULL,
    mode TEXT NOT NULL DEFAULT 'paper' CHECK (mode IN ('paper', 'live')),
    side TEXT NOT NULL CHECK (side IN ('long', 'short')),
    quantity INTEGER NOT NULL CHECK (quantity > 0),
    average_entry_price NUMERIC(14, 4) NOT NULL CHECK (average_entry_price > 0),
    stop_price NUMERIC(14, 4) NOT NULL CHECK (stop_price > 0),
    target_price NUMERIC(14, 4),
    status TEXT NOT NULL DEFAULT 'open' CHECK (status IN ('open', 'closing', 'closed', 'error')),
    opened_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    closed_at TIMESTAMPTZ,
    realized_pnl NUMERIC(14, 4) NOT NULL DEFAULT 0,
    unrealized_pnl NUMERIC(14, 4) NOT NULL DEFAULT 0,
    metadata JSONB NOT NULL DEFAULT '{}'::jsonb
);
CREATE INDEX IF NOT EXISTS idx_positions_open
    ON positions (session_date, mode, status) WHERE status IN ('open', 'closing');

CREATE TABLE IF NOT EXISTS trades (
    id UUID PRIMARY KEY,
    position_id UUID REFERENCES positions(id),
    signal_id UUID REFERENCES signals(id),
    instrument_id BIGINT NOT NULL REFERENCES instruments(id),
    session_date DATE NOT NULL,
    mode TEXT NOT NULL DEFAULT 'paper' CHECK (mode IN ('paper', 'live')),
    side TEXT NOT NULL CHECK (side IN ('long', 'short')),
    quantity INTEGER NOT NULL CHECK (quantity > 0),
    entry_price NUMERIC(14, 4) NOT NULL CHECK (entry_price > 0),
    exit_price NUMERIC(14, 4),
    gross_pnl NUMERIC(14, 4),
    fees NUMERIC(14, 4) NOT NULL DEFAULT 0,
    slippage NUMERIC(14, 4) NOT NULL DEFAULT 0,
    net_pnl NUMERIC(14, 4),
    entry_time TIMESTAMPTZ NOT NULL,
    exit_time TIMESTAMPTZ,
    exit_reason TEXT,
    metadata JSONB NOT NULL DEFAULT '{}'::jsonb
);
CREATE INDEX IF NOT EXISTS idx_trades_session_mode
    ON trades (session_date, mode, exit_time);

CREATE TABLE IF NOT EXISTS risk_events (
    id BIGSERIAL PRIMARY KEY,
    session_date DATE NOT NULL,
    severity TEXT NOT NULL CHECK (severity IN ('info', 'warning', 'critical')),
    rule_key TEXT NOT NULL,
    message TEXT NOT NULL,
    context JSONB NOT NULL DEFAULT '{}'::jsonb,
    created_at TIMESTAMPTZ NOT NULL DEFAULT now()
);
CREATE INDEX IF NOT EXISTS idx_risk_events_session
    ON risk_events (session_date, created_at DESC);

CREATE TABLE IF NOT EXISTS system_events (
    id BIGSERIAL PRIMARY KEY,
    component TEXT NOT NULL,
    event_type TEXT NOT NULL,
    severity TEXT NOT NULL DEFAULT 'info'
        CHECK (severity IN ('debug', 'info', 'warning', 'error', 'critical')),
    message TEXT NOT NULL,
    payload JSONB NOT NULL DEFAULT '{}'::jsonb,
    created_at TIMESTAMPTZ NOT NULL DEFAULT now()
);
CREATE INDEX IF NOT EXISTS idx_system_events_created
    ON system_events (created_at DESC);

CREATE TABLE IF NOT EXISTS backtests (
    id UUID PRIMARY KEY,
    strategy_key TEXT NOT NULL,
    strategy_version TEXT NOT NULL,
    parameters JSONB NOT NULL DEFAULT '{}'::jsonb,
    start_date DATE NOT NULL,
    end_date DATE NOT NULL,
    initial_capital NUMERIC(14, 2) NOT NULL CHECK (initial_capital > 0),
    status TEXT NOT NULL DEFAULT 'queued'
        CHECK (status IN ('queued', 'running', 'completed', 'failed')),
    metrics JSONB NOT NULL DEFAULT '{}'::jsonb,
    created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    completed_at TIMESTAMPTZ,
    CHECK (end_date >= start_date)
);

CREATE TABLE IF NOT EXISTS backtest_trades (
    id BIGSERIAL PRIMARY KEY,
    backtest_id UUID NOT NULL REFERENCES backtests(id) ON DELETE CASCADE,
    instrument_id BIGINT REFERENCES instruments(id),
    session_date DATE NOT NULL,
    side TEXT NOT NULL CHECK (side IN ('long', 'short')),
    quantity INTEGER NOT NULL CHECK (quantity > 0),
    entry_time TIMESTAMPTZ NOT NULL,
    entry_price NUMERIC(14, 4) NOT NULL,
    exit_time TIMESTAMPTZ,
    exit_price NUMERIC(14, 4),
    gross_pnl NUMERIC(14, 4),
    fees NUMERIC(14, 4) NOT NULL DEFAULT 0,
    slippage NUMERIC(14, 4) NOT NULL DEFAULT 0,
    net_pnl NUMERIC(14, 4),
    exit_reason TEXT
);
CREATE INDEX IF NOT EXISTS idx_backtest_trades_parent
    ON backtest_trades (backtest_id, session_date);

CREATE TABLE IF NOT EXISTS daily_performance (
    session_date DATE NOT NULL,
    mode TEXT NOT NULL CHECK (mode IN ('paper', 'live')),
    starting_equity NUMERIC(14, 2) NOT NULL,
    ending_equity NUMERIC(14, 2),
    gross_pnl NUMERIC(14, 2) NOT NULL DEFAULT 0,
    fees NUMERIC(14, 2) NOT NULL DEFAULT 0,
    net_pnl NUMERIC(14, 2) NOT NULL DEFAULT 0,
    trade_count INTEGER NOT NULL DEFAULT 0,
    max_drawdown NUMERIC(14, 2) NOT NULL DEFAULT 0,
    created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    updated_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    PRIMARY KEY (session_date, mode)
);
