-- Milestone 4: live-data paper trading.

-- One row per trader process (live market data) or replay of a past session.
-- Replays are kept apart from live-data paper results via run_id/kind.
CREATE TABLE IF NOT EXISTS paper_runs (
    id UUID PRIMARY KEY,
    kind TEXT NOT NULL CHECK (kind IN ('live_data', 'replay')),
    strategy_key TEXT NOT NULL,
    strategy_version TEXT NOT NULL,
    params JSONB NOT NULL DEFAULT '{}'::jsonb,
    symbols TEXT[] NOT NULL,
    timeframe TEXT NOT NULL,
    risk JSONB NOT NULL DEFAULT '{}'::jsonb,
    replay_date DATE,
    status TEXT NOT NULL DEFAULT 'running'
        CHECK (status IN ('running', 'waiting', 'stopped', 'completed', 'failed')),
    started_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    ended_at TIMESTAMPTZ,
    last_heartbeat_at TIMESTAMPTZ,
    heartbeat JSONB NOT NULL DEFAULT '{}'::jsonb
);
CREATE INDEX IF NOT EXISTS idx_paper_runs_kind_started ON paper_runs (kind, started_at DESC);

ALTER TABLE signals ADD COLUMN IF NOT EXISTS run_id UUID REFERENCES paper_runs(id);
ALTER TABLE signals ADD COLUMN IF NOT EXISTS decision_reason TEXT;
ALTER TABLE orders ADD COLUMN IF NOT EXISTS run_id UUID REFERENCES paper_runs(id);
ALTER TABLE orders ADD COLUMN IF NOT EXISTS filled_price NUMERIC(14, 4);
ALTER TABLE orders ADD COLUMN IF NOT EXISTS filled_at TIMESTAMPTZ;
ALTER TABLE orders ADD COLUMN IF NOT EXISTS fees NUMERIC(14, 4) NOT NULL DEFAULT 0;
ALTER TABLE positions ADD COLUMN IF NOT EXISTS run_id UUID REFERENCES paper_runs(id);
ALTER TABLE positions ADD COLUMN IF NOT EXISTS signal_id UUID REFERENCES signals(id);
ALTER TABLE positions ADD COLUMN IF NOT EXISTS initial_risk NUMERIC(14, 4);
ALTER TABLE trades ADD COLUMN IF NOT EXISTS run_id UUID REFERENCES paper_runs(id);
ALTER TABLE trades ADD COLUMN IF NOT EXISTS initial_risk NUMERIC(14, 4);
ALTER TABLE risk_events ADD COLUMN IF NOT EXISTS run_id UUID REFERENCES paper_runs(id);

CREATE INDEX IF NOT EXISTS idx_signals_run ON signals (run_id, session_date);
CREATE INDEX IF NOT EXISTS idx_orders_run ON orders (run_id, requested_at);
CREATE INDEX IF NOT EXISTS idx_positions_run_status ON positions (run_id, status);
CREATE INDEX IF NOT EXISTS idx_trades_run_session ON trades (run_id, session_date);
CREATE INDEX IF NOT EXISTS idx_risk_events_run ON risk_events (run_id, created_at DESC);
