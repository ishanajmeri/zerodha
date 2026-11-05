-- A user's request, from the dashboard, to close an open paper position at market. The trader that holds the
-- position closes it on its next loop pass (exit reason "manual_exit").
ALTER TABLE positions ADD COLUMN IF NOT EXISTS exit_requested_at TIMESTAMPTZ;
