-- Milestone 2: Kite read-only integration.

ALTER TABLE instruments ADD COLUMN IF NOT EXISTS name TEXT;
ALTER TABLE instruments ADD COLUMN IF NOT EXISTS segment TEXT;
ALTER TABLE instruments ADD COLUMN IF NOT EXISTS last_synced_at TIMESTAMPTZ;

-- One row per successful Kite login. Access tokens are bearer credentials for the
-- account: this table must never be exposed through the API or logs.
CREATE TABLE IF NOT EXISTS broker_sessions (
    id BIGSERIAL PRIMARY KEY,
    broker TEXT NOT NULL DEFAULT 'kite',
    user_id TEXT NOT NULL,
    user_name TEXT,
    access_token TEXT NOT NULL,
    login_time TIMESTAMPTZ NOT NULL,
    expires_at TIMESTAMPTZ NOT NULL,
    invalidated_at TIMESTAMPTZ,
    created_at TIMESTAMPTZ NOT NULL DEFAULT now()
);
CREATE INDEX IF NOT EXISTS idx_broker_sessions_latest
    ON broker_sessions (broker, created_at DESC);

-- Tracks how far each instrument/timeframe has been backfilled, so reruns resume.
CREATE TABLE IF NOT EXISTS candle_ingestion_state (
    instrument_id BIGINT NOT NULL REFERENCES instruments(id),
    timeframe TEXT NOT NULL,
    earliest_candle TIMESTAMPTZ,
    latest_candle TIMESTAMPTZ,
    rows_ingested BIGINT NOT NULL DEFAULT 0,
    rows_rejected BIGINT NOT NULL DEFAULT 0,
    updated_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    PRIMARY KEY (instrument_id, timeframe)
);
