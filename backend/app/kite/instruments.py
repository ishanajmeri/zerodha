"""Daily sync of the NSE cash-equity instrument master from Kite.

intraday_short_eligible is deliberately left untouched (default FALSE): the Kite
instrument dump says nothing about MIS/short eligibility, which must come from
Zerodha's own list in a later step.
"""

import re
from datetime import datetime, timezone

from app.db import connect
from app.kite.client import ReadOnlyKite

# Non-EQ series that Kite lists as "SYMBOL-XX" (trade-for-trade, SME, bonds, ...).
# Not a blanket "-" filter: real EQ symbols such as BAJAJ-AUTO contain hyphens.
_NON_EQ_SERIES = re.compile(r"-(BE|BZ|BL|BT|SM|ST|IL|IV|GB|GS|SG|RR|E\d|N\d|X\d|Y\d|Z\d)$")


def select_cash_equities(rows: list[dict]) -> list[dict]:
    out = []
    for r in rows:
        if r.get("exchange") != "NSE" or r.get("segment") != "NSE" or r.get("instrument_type") != "EQ":
            continue
        if _NON_EQ_SERIES.search(r["tradingsymbol"]):
            continue
        out.append(
            {
                "tradingsymbol": r["tradingsymbol"],
                "instrument_token": int(r["instrument_token"]),
                "name": r.get("name") or None,
                "segment": r["segment"],
                "lot_size": int(r.get("lot_size") or 1),
                "tick_size": r.get("tick_size") or 0.05,
            }
        )
    return out


def sync_instruments(kite: ReadOnlyKite) -> dict:
    equities = select_cash_equities(kite.instruments("NSE"))
    if len(equities) < 500:
        # A truncated or failed dump must not deactivate the whole universe.
        raise RuntimeError(f"Instrument dump looks incomplete ({len(equities)} equities); not applying")
    synced_at = datetime.now(timezone.utc)
    with connect() as conn, conn.transaction():
        conn.execute(
            """
            CREATE TEMP TABLE staging_instruments (
                tradingsymbol TEXT, instrument_token BIGINT, name TEXT, segment TEXT,
                lot_size INTEGER, tick_size NUMERIC(12, 6)
            ) ON COMMIT DROP
            """
        )
        with conn.cursor().copy(
            "COPY staging_instruments (tradingsymbol, instrument_token, name, segment, lot_size, tick_size) FROM STDIN"
        ) as copy:
            for e in equities:
                copy.write_row(
                    (e["tradingsymbol"], e["instrument_token"], e["name"], e["segment"], e["lot_size"], e["tick_size"])
                )

        deactivated = conn.execute(
            """
            UPDATE instruments SET is_active = FALSE, updated_at = now()
            WHERE exchange = 'NSE' AND is_active AND instrument_type = 'EQ'
              AND tradingsymbol NOT IN (SELECT tradingsymbol FROM staging_instruments)
            """
        ).rowcount
        # A token that moved to a new symbol (rename) would collide on (exchange, instrument_token);
        # park the old row's token at a negative placeholder so the new symbol can take it.
        conn.execute(
            """
            UPDATE instruments i SET instrument_token = -i.id, is_active = FALSE, updated_at = now()
            FROM staging_instruments s
            WHERE i.exchange = 'NSE' AND i.instrument_type = 'EQ' AND i.instrument_token = s.instrument_token
              AND i.tradingsymbol <> s.tradingsymbol
            """
        )
        upserted = conn.execute(
            """
            INSERT INTO instruments (exchange, tradingsymbol, instrument_token, instrument_type, name, segment,
                                     lot_size, tick_size, is_active, source, last_synced_at)
            SELECT 'NSE', tradingsymbol, instrument_token, 'EQ', name, segment, lot_size, tick_size,
                   TRUE, 'kite_instruments', %s
            FROM staging_instruments
            ON CONFLICT (exchange, tradingsymbol) DO UPDATE SET
                instrument_token = EXCLUDED.instrument_token,
                name = EXCLUDED.name,
                segment = EXCLUDED.segment,
                lot_size = EXCLUDED.lot_size,
                tick_size = EXCLUDED.tick_size,
                is_active = TRUE,
                last_synced_at = EXCLUDED.last_synced_at,
                updated_at = now()
            """,
            (synced_at,),
        ).rowcount
        conn.execute(
            """
            INSERT INTO system_events (component, event_type, message, payload)
            VALUES ('instruments', 'sync_completed', 'NSE instrument master synced',
                    jsonb_build_object('upserted', %s::int, 'deactivated', %s::int))
            """,
            (upserted, deactivated),
        )
    return {"equities": len(equities), "upserted": upserted, "deactivated": deactivated}
