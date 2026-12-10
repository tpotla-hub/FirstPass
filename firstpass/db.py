"""Postgres connection helpers and idempotent schema setup."""

from __future__ import annotations

from pathlib import Path

import psycopg
from pgvector.psycopg import register_vector

from firstpass.config import get_settings

SCHEMA_FILE = Path(__file__).with_name("schema.sql")


def connect(database_url: str | None = None, *, vector: bool = True) -> psycopg.Connection:
    """Open a connection. With vector=True, registers the pgvector type adapter
    (requires the extension to exist; call init_db() first on a fresh database)."""
    conn = psycopg.connect(database_url or get_settings().database_url)
    if vector:
        register_vector(conn)
    return conn


def init_db(database_url: str | None = None) -> None:
    """Idempotent setup: enable pgvector and create tables if missing."""
    with connect(database_url, vector=False) as conn:
        conn.execute(SCHEMA_FILE.read_text())
        conn.commit()
