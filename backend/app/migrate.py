"""Minimal forward-only SQL migration runner.

Applies backend/sql/NNN_*.sql files in order, once each, recording them in
schema_migrations. Every migration file must be safe to run against a database
that was bootstrapped by the old docker-entrypoint-initdb.d mount (001 uses
IF NOT EXISTS for that reason).
"""

import logging
from pathlib import Path

from app.db import connect

log = logging.getLogger(__name__)

SQL_DIR = Path(__file__).resolve().parent.parent / "sql"
# Arbitrary constant so concurrent starters (api + cli) don't race on migrations.
_ADVISORY_LOCK_KEY = 74_210_001


def migration_files() -> list[Path]:
    return sorted(SQL_DIR.glob("[0-9][0-9][0-9]_*.sql"))


def run_migrations() -> list[str]:
    applied_now: list[str] = []
    with connect() as conn:
        conn.execute("SELECT pg_advisory_lock(%s)", (_ADVISORY_LOCK_KEY,))
        try:
            conn.execute(
                """
                CREATE TABLE IF NOT EXISTS schema_migrations (
                    filename TEXT PRIMARY KEY,
                    applied_at TIMESTAMPTZ NOT NULL DEFAULT now()
                )
                """
            )
            conn.commit()
            done = {r["filename"] for r in conn.execute("SELECT filename FROM schema_migrations")}
            for path in migration_files():
                if path.name in done:
                    continue
                log.info("Applying migration %s", path.name)
                with conn.transaction():
                    conn.execute(path.read_text(encoding="utf-8"))
                    conn.execute("INSERT INTO schema_migrations (filename) VALUES (%s)", (path.name,))
                applied_now.append(path.name)
        finally:
            conn.execute("SELECT pg_advisory_unlock(%s)", (_ADVISORY_LOCK_KEY,))
    return applied_now
