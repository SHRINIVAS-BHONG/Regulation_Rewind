"""Database connections.

Two kinds: `owner` creates tables and loads regulations. `Database` is what the web app
uses, with fewer rights and only one company's rows visible at a time.
"""

from __future__ import annotations

import os
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path

import psycopg
from pgvector.psycopg import register_vector
from psycopg.rows import dict_row
from psycopg_pool import ConnectionPool

DEFAULT_URL = "postgresql://strata:local-development-only@127.0.0.1:5546/strata"


def url() -> str:
    return os.environ.get("STRATA_DATABASE_URL", DEFAULT_URL)


@contextmanager
def owner(address: str | None = None) -> Iterator[psycopg.Connection]:
    with psycopg.connect(address or url(), row_factory=dict_row, connect_timeout=5) as conn:
        if conn.execute("SELECT to_regclass('passages') AS t").fetchone()["t"] is None:
            conn.execute(Path(__file__).with_name("schema.sql").read_text(encoding="utf-8"))
            conn.commit()
        if conn.execute("SELECT to_regclass('people') AS t").fetchone()["t"] is None:
            # Added later, so a database made before accounts existed gets them here.
            conn.execute(Path(__file__).with_name("accounts.sql").read_text(encoding="utf-8"))
            conn.commit()
        register_vector(conn)
        yield conn


class Database:
    def __init__(self, address: str | None = None, size: int = 8):
        def prepare(conn: psycopg.Connection) -> None:
            register_vector(conn)
            conn.execute("SET ROLE strata_app")
            conn.execute("SET statement_timeout = '15s'")
            conn.commit()

        self.pool = ConnectionPool(
            address or url(),
            min_size=1,
            max_size=size,
            kwargs={"row_factory": dict_row, "connect_timeout": 5},
            configure=prepare,
            check=ConnectionPool.check_connection,  # replaces connections that have died
            timeout=10,
            open=True,
        )

    @contextmanager
    def session(self, org_id: str | None = None) -> Iterator[psycopg.Connection]:
        """One transaction that sees public regulations and, if given, one company's rows."""
        with self.pool.connection() as conn, conn.transaction():
            # Local to this transaction, so it cannot leak to the next user of the connection.
            conn.execute("SELECT set_config('strata.org', %s, true)", (org_id or "",))
            yield conn

    def close(self) -> None:
        self.pool.close()
