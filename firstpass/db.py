"""Postgres connection helpers. Schema is designed in Prompt 2; for now only the extension."""

from __future__ import annotations

import psycopg
from pgvector.psycopg import register_vector

from firstpass.config import get_settings


def connect(database_url: str | None = None, *, vector: bool = True) -> psycopg.Connection:
    """Open a connection. With vector=True, registers the pgvector type adapter
    (requires the extension to exist; call init_db() first on a fresh database)."""
    conn = psycopg.connect(database_url or get_settings().database_url)
    if vector:
        register_vector(conn)
    return conn


def init_db(database_url: str | None = None) -> None:
    """Idempotent database setup. Currently: enable pgvector."""
    with connect(database_url, vector=False) as conn:
        conn.execute("CREATE EXTENSION IF NOT EXISTS vector")
        conn.commit()
