"""Postgres connection helpers and schema migrations."""

from __future__ import annotations

import logging
import re
from importlib import resources

import psycopg
from psycopg.rows import dict_row

log = logging.getLogger(__name__)


def connect(url: str, autocommit: bool = False) -> psycopg.Connection:
    return psycopg.connect(url, autocommit=autocommit, row_factory=dict_row)


async def aconnect(url: str, autocommit: bool = False) -> psycopg.AsyncConnection:
    return await psycopg.AsyncConnection.connect(url, autocommit=autocommit, row_factory=dict_row)


def migrate(conn: psycopg.Connection) -> list[str]:
    """Apply any migrations not yet applied. Safe to run concurrently from several processes."""
    applied: list[str] = []
    with conn.transaction():
        conn.execute("SELECT pg_advisory_xact_lock(7480001)")
        conn.execute(
            "CREATE TABLE IF NOT EXISTS schema_migrations (name text PRIMARY KEY, applied_at timestamptz NOT NULL DEFAULT now())"
        )
        done = {r["name"] for r in conn.execute("SELECT name FROM schema_migrations").fetchall()}
        files = sorted(
            f for f in resources.files("wakari.migrations").iterdir() if f.name.endswith(".sql")
        )
        for f in files:
            if f.name in done:
                continue
            log.info("applying migration %s", f.name)
            conn.execute(f.read_text())
            conn.execute("INSERT INTO schema_migrations (name) VALUES (%s)", (f.name,))
            applied.append(f.name)
    return applied


_SAFE = re.compile(r"[^a-z0-9]+")


def ensure_vector_index(conn: psycopg.Connection, model: str, dim: int) -> None:
    """One HNSW index per embedding model, with its fixed dimension (knowledge-store.md §5.1)."""
    name = "chunk_emb_" + _SAFE.sub("_", model.lower()).strip("_")[:40] + f"_{dim}"
    exists = conn.execute("SELECT 1 FROM pg_indexes WHERE indexname = %s", (name,)).fetchone()
    if exists:
        return
    literal = model.replace("'", "''")
    conn.execute(
        f"CREATE INDEX IF NOT EXISTS {name} ON chunk_embeddings "
        f"USING hnsw ((embedding::vector({dim})) vector_cosine_ops) WHERE model = '{literal}'"
    )
