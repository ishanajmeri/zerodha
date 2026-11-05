-- An optional limit price for a manual exit from the dashboard. NULL = exit at market. With a limit, the exit
-- stays pending until price trades at or through it (long: last >= limit; short: last <= limit).
ALTER TABLE positions ADD COLUMN IF NOT EXISTS exit_limit_price NUMERIC(14, 4);
