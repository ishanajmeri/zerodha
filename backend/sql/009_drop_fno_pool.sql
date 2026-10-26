-- One stock pool only: every liquid MIS stock. The F&O pool is gone.
DELETE FROM stock_pool WHERE pool <> 'liquid';
ALTER TABLE stock_pool DROP CONSTRAINT IF EXISTS stock_pool_pkey;
ALTER TABLE stock_pool DROP COLUMN pool;
ALTER TABLE stock_pool ADD PRIMARY KEY (pool_date, symbol);
