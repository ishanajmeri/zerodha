-- Nifty 50 as a data-only instrument (market filter for strategies). Never traded.
INSERT INTO instruments (exchange, tradingsymbol, instrument_token, instrument_type, name, segment, lot_size,
                         tick_size, is_active, source)
VALUES ('NSE', 'NIFTY 50', 256265, 'INDEX', 'NIFTY 50', 'INDICES', 1, 0.05, TRUE, 'manual')
ON CONFLICT (exchange, tradingsymbol) DO NOTHING;
