"""Facts about the running system: record counts, space used, activity, bus and queue health.

Used by the explorer's System page. Everything here is read-only except `bump`, which increments
the daily usage counters in the `activity` table.
"""

from __future__ import annotations

import os
import time
from datetime import date, timedelta
from pathlib import Path
from typing import Any

import httpx
import psycopg
from rdflib.namespace import RDF, SKOS

from .graph import ENTITIES_GRAPH
from .rdfstore import encode
from .vocab import SCHEMA

DAYS = 30


def bump(conn: psycopg.Connection, kind: str, n: int = 1) -> None:
    conn.execute(
        "INSERT INTO activity (day, kind, n) VALUES (current_date, %s, %s) "
        "ON CONFLICT (day, kind) DO UPDATE SET n = activity.n + EXCLUDED.n",
        (kind, n),
    )


def counts(conn: psycopg.Connection) -> dict[str, Any]:
    ents = encode(ENTITIES_GRAPH)
    rdf_type = encode(RDF.type)

    def typed(cls) -> int:
        return conn.execute(
            "SELECT count(DISTINCT s) AS n FROM quads WHERE g = %s AND p = %s AND o = %s", (ents, rdf_type, encode(cls))
        ).fetchone()["n"]

    r = conn.execute(
        """
        SELECT (SELECT count(*) FROM documents) AS documents,
               (SELECT count(*) FROM chunks) AS chunks,
               (SELECT count(*) FROM chunk_embeddings) AS embeddings,
               (SELECT count(*) FROM quads) AS quads,
               (SELECT count(DISTINCT g) FROM quads) AS graphs,
               (SELECT count(*) FROM attachments) AS attachments,
               (SELECT coalesce(sum(bytes), 0) FROM attachments) AS attachment_bytes,
               (SELECT count(*) FROM attachments WHERE length(text) > 0) AS attachments_with_text,
               (SELECT count(*) FROM events) AS events,
               (SELECT count(*) FROM dead_letters) AS dead_letters
        """
    ).fetchone()
    out = dict(r)
    out["people"] = typed(SCHEMA.Person)
    out["organizations"] = typed(SCHEMA.Organization)
    out["places"] = typed(SCHEMA.Place)
    out["topics"] = typed(SKOS.Concept)
    out["documents_by_kind"] = conn.execute(
        "SELECT kind, sensitivity, count(*) AS n FROM documents GROUP BY kind, sensitivity ORDER BY n DESC"
    ).fetchall()
    out["embeddings_by_model"] = conn.execute(
        "SELECT model, count(*) AS n, max(vector_dims(embedding)) AS dims FROM chunk_embeddings GROUP BY model ORDER BY n DESC"
    ).fetchall()
    out["events_by_type"] = conn.execute(
        "SELECT type, count(*) AS n, max(received_at) AS last FROM events GROUP BY type ORDER BY n DESC LIMIT 20"
    ).fetchall()
    out["attachments_by_method"] = conn.execute(
        "SELECT coalesce(extract_method, 'none') AS method, count(*) AS n, count(error) AS errors FROM attachments GROUP BY 1 ORDER BY n DESC"
    ).fetchall()
    return out


def storage(conn: psycopg.Connection) -> dict[str, Any]:
    db = conn.execute("SELECT current_database() AS name, pg_database_size(current_database()) AS bytes").fetchone()
    tables = conn.execute(
        """
        SELECT c.relname AS name,
               c.reltuples::bigint AS est_rows,
               pg_table_size(c.oid) AS table_bytes,
               pg_indexes_size(c.oid) AS index_bytes,
               pg_total_relation_size(c.oid) AS total_bytes
        FROM pg_class c JOIN pg_namespace n ON n.oid = c.relnamespace
        WHERE c.relkind = 'r' AND n.nspname = current_schema()
        ORDER BY pg_total_relation_size(c.oid) DESC
        """
    ).fetchall()
    indexes = conn.execute(
        """
        SELECT s.indexrelname AS name, s.relname AS table_name, pg_relation_size(s.indexrelid) AS bytes, s.idx_scan AS scans
        FROM pg_stat_user_indexes s ORDER BY pg_relation_size(s.indexrelid) DESC LIMIT 15
        """
    ).fetchall()
    return {"database": db, "tables": tables, "indexes": indexes}


def access(conn: psycopg.Connection) -> dict[str, Any]:
    dbstats = conn.execute(
        """
        SELECT numbackends AS connections, xact_commit AS commits, xact_rollback AS rollbacks,
               blks_read, blks_hit, tup_returned, tup_fetched, tup_inserted, tup_updated, tup_deleted,
               stats_reset, (SELECT pg_postmaster_start_time()) AS started
        FROM pg_stat_database WHERE datname = current_database()
        """
    ).fetchone()
    hit = dbstats["blks_hit"] or 0
    read = dbstats["blks_read"] or 0
    dbstats = dict(dbstats)
    dbstats["cache_hit_ratio"] = (hit / (hit + read)) if (hit + read) else None
    tables = conn.execute(
        """
        SELECT relname AS name, seq_scan, coalesce(idx_scan, 0) AS idx_scan, n_tup_ins AS inserts, n_tup_upd AS updates,
               n_tup_del AS deletes, n_live_tup AS live, n_dead_tup AS dead,
               greatest(last_vacuum, last_autovacuum) AS vacuumed, greatest(last_analyze, last_autoanalyze) AS analyzed
        FROM pg_stat_user_tables ORDER BY seq_scan + coalesce(idx_scan, 0) DESC
        """
    ).fetchall()
    return {"database": dbstats, "tables": tables}


def activity(conn: psycopg.Connection, days: int = DAYS) -> dict[str, list[dict[str, Any]]]:
    """Daily series for the last `days` days, zero-filled. Usage counters plus ingest activity."""
    since = date.today() - timedelta(days=days - 1)
    series: dict[str, dict[date, int]] = {}
    for r in conn.execute("SELECT day, kind, n FROM activity WHERE day >= %s", (since,)).fetchall():
        series.setdefault(r["kind"], {})[r["day"]] = r["n"]
    for label, sql in {
        "events received": "SELECT received_at::date AS day, count(*) AS n FROM events WHERE received_at >= %s GROUP BY 1",
        "documents indexed": "SELECT ingested_at::date AS day, count(*) AS n FROM documents WHERE ingested_at >= %s GROUP BY 1",
    }.items():
        for r in conn.execute(sql, (since,)).fetchall():
            series.setdefault(label, {})[r["day"]] = r["n"]
    days_list = [since + timedelta(days=i) for i in range(days)]
    order = ["documents indexed", "events received", "search", "ask", "sparql", "page view", "attachment download"]
    kinds = [k for k in order if k in series] + sorted(k for k in series if k not in order)
    return {k: [{"day": d, "n": series[k].get(d, 0)} for d in days_list] for k in kinds}


def queue(conn: psycopg.Connection) -> dict[str, Any]:
    jobs = {r["status"]: r["n"] for r in conn.execute("SELECT status, count(*) AS n FROM jobs GROUP BY status").fetchall()}
    oldest = conn.execute(
        "SELECT min(created_at) AS t FROM jobs WHERE status IN ('queued', 'running')"
    ).fetchone()["t"]
    recent_failures = conn.execute(
        "SELECT j.id, e.type, j.attempts, j.last_error, j.updated_at FROM jobs j JOIN events e ON e.pk = j.event_pk "
        "WHERE j.last_error IS NOT NULL ORDER BY j.updated_at DESC LIMIT 5"
    ).fetchall()
    return {"jobs": jobs, "oldest_pending": oldest, "recent_failures": recent_failures}


_blob_cache: dict[str, Any] = {}


def blob_store(blob_dir: Path | None, ttl: float = 60) -> dict[str, Any] | None:
    """Files and bytes in the attachment store (cached briefly; it's a directory walk)."""
    if blob_dir is None:
        return None
    key = str(blob_dir)
    hit = _blob_cache.get(key)
    if hit and time.monotonic() - hit[0] < ttl:
        return hit[1]
    files = 0
    size = 0
    if blob_dir.is_dir():
        for root, _dirs, names in os.walk(blob_dir):
            for n in names:
                try:
                    size += os.stat(os.path.join(root, n)).st_size
                    files += 1
                except OSError:
                    pass
    result = {"path": key, "files": files, "bytes": size, "exists": blob_dir.is_dir()}
    _blob_cache[key] = (time.monotonic(), result)
    return result


def bus(monitor_url: str | None) -> dict[str, Any] | None:
    """Stream and consumer state from the NATS monitoring endpoint, if configured."""
    if not monitor_url:
        return None
    base = monitor_url.rstrip("/")
    try:
        with httpx.Client(timeout=2) as client:
            varz = client.get(f"{base}/varz").json()
            jsz = client.get(f"{base}/jsz", params={"streams": "true", "consumers": "true"}).json()
    except Exception as e:  # monitoring is optional
        return {"error": f"{type(e).__name__}: {e}"}
    streams = []
    for acct in jsz.get("account_details") or []:
        for s in acct.get("stream_detail") or []:
            st = s.get("state") or {}
            streams.append({
                "name": s.get("name"),
                "messages": st.get("messages"),
                "bytes": st.get("bytes"),
                "first": st.get("first_ts"),
                "last": st.get("last_ts"),
                "consumers": [
                    {"name": c.get("name"), "pending": c.get("num_pending"), "ack_pending": c.get("num_ack_pending"),
                     "redelivered": c.get("num_redelivered"), "delivered": (c.get("delivered") or {}).get("stream_seq")}
                    for c in s.get("consumer_detail") or []
                ],
            })
    return {
        "version": varz.get("version"),
        "uptime": varz.get("uptime"),
        "connections": varz.get("connections"),
        "in_msgs": varz.get("in_msgs"),
        "out_msgs": varz.get("out_msgs"),
        "in_bytes": varz.get("in_bytes"),
        "out_bytes": varz.get("out_bytes"),
        "storage": jsz.get("storage"),
        "streams": streams,
    }
