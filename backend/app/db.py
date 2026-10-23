from contextlib import contextmanager
from typing import Iterator

import psycopg
from psycopg.rows import dict_row

from app.config import settings


@contextmanager
def connect() -> Iterator[psycopg.Connection]:
    """Open a short-lived connection; commits on success, rolls back on error."""
    with psycopg.connect(settings.psycopg_dsn, row_factory=dict_row) as conn:
        yield conn
