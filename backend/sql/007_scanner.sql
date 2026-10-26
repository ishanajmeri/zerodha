-- Intraday breakdown scanner.

-- stock_pool holds more than one daily pool: 'fno' (the trader's F&O pool) and 'liquid'
-- (every liquid MIS stock, scanned by the breakdown scanner).
ALTER TABLE stock_pool ADD COLUMN IF NOT EXISTS pool TEXT NOT NULL DEFAULT 'fno';
ALTER TABLE stock_pool DROP CONSTRAINT IF EXISTS stock_pool_pkey;
ALTER TABLE stock_pool ADD PRIMARY KEY (pool, pool_date, symbol);

-- One row per stock per scan (every 5 minutes from 09:30). `passed` = every required rule held;
-- `checks` keeps each rule's result so near-misses are visible too.
CREATE TABLE IF NOT EXISTS scanner_results (
    scan_at TIMESTAMPTZ NOT NULL,
    symbol TEXT NOT NULL,
    session_date DATE NOT NULL,
    passed BOOLEAN NOT NULL,
    fresh BOOLEAN NOT NULL DEFAULT FALSE,  -- first 5m close below the opening-range low today
    price NUMERIC(14, 4) NOT NULL,
    prev_close NUMERIC(14, 4),
    vwap NUMERIC(14, 4),
    rvol NUMERIC(10, 2),
    or_high NUMERIC(14, 4),
    or_low NUMERIC(14, 4),
    spread_pct NUMERIC(8, 4),
    stop NUMERIC(14, 4),
    target NUMERIC(14, 4),
    reward_risk NUMERIC(8, 2),
    checks JSONB NOT NULL,
    PRIMARY KEY (scan_at, symbol)
);
CREATE INDEX IF NOT EXISTS idx_scanner_results_day ON scanner_results (session_date, passed, scan_at DESC);
