-- Bearish score (0-100) for the breakdown scanner, and the industry it compares each stock with.

-- NSE's industry classification (Nifty Total Market list); NULL for stocks outside it.
ALTER TABLE instruments ADD COLUMN IF NOT EXISTS industry TEXT;

ALTER TABLE scanner_results ADD COLUMN IF NOT EXISTS score NUMERIC(6, 2);
-- Points per component: vwap_prev_close (25), breakdown (25), rvol (20), sector_market (15), spread_liquidity (15).
ALTER TABLE scanner_results ADD COLUMN IF NOT EXISTS points JSONB;
ALTER TABLE scanner_results ADD COLUMN IF NOT EXISTS industry TEXT;
ALTER TABLE scanner_results ADD COLUMN IF NOT EXISTS sector_chg_pct NUMERIC(8, 3);
ALTER TABLE scanner_results ADD COLUMN IF NOT EXISTS market_chg_pct NUMERIC(8, 3);
ALTER TABLE scanner_results ADD COLUMN IF NOT EXISTS turnover_cr NUMERIC(14, 2);
ALTER TABLE scanner_results ADD COLUMN IF NOT EXISTS qty INTEGER;  -- position size at RISK_PER_TRADE_INR
CREATE INDEX IF NOT EXISTS idx_scanner_results_score ON scanner_results (scan_at, score DESC);
