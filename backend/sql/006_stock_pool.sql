-- Daily stock pool: the stocks the morning screen may pick from, rebuilt before each open.
-- One row per F&O stock per day, with why it was left out (empty reasons = in the pool).
CREATE TABLE IF NOT EXISTS stock_pool (
    pool_date DATE NOT NULL,
    symbol TEXT NOT NULL,
    -- NSE cash equity on Zerodha's MIS list: can be traded intraday (incl. shorts) at all.
    tradable BOOLEAN NOT NULL,
    mis_leverage NUMERIC(6, 2),
    prev_close NUMERIC(14, 4),
    turnover_cr NUMERIC(14, 2),
    sessions INTEGER,
    selected BOOLEAN NOT NULL,
    reasons TEXT[] NOT NULL DEFAULT '{}',
    created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    PRIMARY KEY (pool_date, symbol)
);
