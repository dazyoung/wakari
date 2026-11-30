"""Event bus monitor for the explorer: browse the JetStream buffer and the Postgres event record,
and stream live events to the browser. Read-only: it never acks, creates consumers or publishes."""

from __future__ import annotations

import asyncio
import json
import logging
import re
from datetime import datetime, timezone
from typing import Any

import psycopg

from .. import bus

log = logging.getLogger("wakari.web.bus")

SUBJECT_PATTERN = re.compile(r"^[A-Za-z0-9_\-*>.]+$")
MAX_SCAN = 1000
PREVIEW_BYTES = 20_000


def subject_matches(pattern: str, subject: str) -> bool:
    """NATS wildcard matching: `*` is one token, `>` is one or more trailing tokens."""
    p = pattern.split(".")
    s = subject.split(".")
    for i, tok in enumerate(p):
        if tok == ">":
            return len(s) > i
        if i >= len(s) or (tok != "*" and tok != s[i]):
            return False
    return len(p) == len(s)


def clean_pattern(pattern: str | None, default: str = "wakari.evt.>") -> str:
    pattern = (pattern or "").strip()
    if not pattern or not SUBJECT_PATTERN.match(pattern):
        return default
    return pattern


def _decode(data: bytes | None) -> tuple[dict[str, Any] | None, str]:
    raw = (data or b"").decode("utf-8", errors="replace")
    try:
        ev = json.loads(raw)
        return (ev if isinstance(ev, dict) else None), raw
    except ValueError:
        return None, raw


def message_row(subject: str, seq: int | None, time: datetime | None, data: bytes | None) -> dict[str, Any]:
    ev, raw = _decode(data)
    pretty = json.dumps(ev, indent=2, ensure_ascii=False) if ev is not None else raw
    truncated = len(pretty) > PREVIEW_BYTES
    return {
        "seq": seq,
        "subject": subject,
        "time": time,
        "source": (ev or {}).get("source"),
        "type": (ev or {}).get("type"),
        "id": (ev or {}).get("id"),
        "event_time": (ev or {}).get("time"),
        "text": ((ev or {}).get("data") or {}).get("text") if isinstance((ev or {}).get("data"), dict) else None,
        "sensitivity": (ev or {}).get("sensitivity"),
        "valid_json": ev is not None,
        "bytes": len(data or b""),
        "payload": pretty[:PREVIEW_BYTES],
        "truncated": truncated,
    }


def _filter(row: dict[str, Any], pattern: str, source: str, text: str) -> bool:
    if not subject_matches(pattern, row["subject"]):
        return False
    if source and source.lower() not in (row["source"] or "").lower():
        return False
    if text and text.lower() not in row["payload"].lower():
        return False
    return True


async def browse_stream(nc, pattern: str, source: str = "", text: str = "", limit: int = 50,
                        before: int | None = None) -> dict[str, Any]:
    """Newest-first messages still held in the JetStream buffer."""
    js = nc.jetstream()
    info = await js.stream_info(bus.STREAM)
    first, last = info.state.first_seq, info.state.last_seq
    seq = min(before - 1, last) if before else last
    rows: list[dict[str, Any]] = []
    scanned = 0
    while seq >= first and len(rows) < limit and scanned < MAX_SCAN:
        scanned += 1
        try:
            m = await js.get_msg(bus.STREAM, seq, direct=True)
        except Exception:  # deleted or expired message
            seq -= 1
            continue
        row = message_row(m.subject or "", m.seq, m.time, m.data)
        if _filter(row, pattern, source, text):
            rows.append(row)
        seq -= 1
    return {"rows": rows, "next_before": seq + 1 if seq >= first else None, "first": first, "last": last,
            "scanned": scanned}


def browse_record(conn: psycopg.Connection, pattern: str, source: str = "", text: str = "", limit: int = 50,
                  before: int | None = None) -> dict[str, Any]:
    """Newest-first events from the Postgres record (kept forever, unlike the bus buffer)."""
    from ..events import subject_for

    rows: list[dict[str, Any]] = []
    cursor = before
    scanned = 0
    while len(rows) < limit and scanned < MAX_SCAN * 5:
        batch = conn.execute(
            "SELECT pk, received_at, envelope FROM events WHERE (%(before)s::bigint IS NULL OR pk < %(before)s) "
            "AND (%(source)s = '' OR envelope->>'source' ILIKE '%%' || %(source)s || '%%') "
            "AND (%(text)s = '' OR envelope::text ILIKE '%%' || %(text)s || '%%') "
            "ORDER BY pk DESC LIMIT 200",
            {"before": cursor, "source": source, "text": text},
        ).fetchall()
        if not batch:
            cursor = None
            break
        for r in batch:
            scanned += 1
            cursor = r["pk"]
            env = r["envelope"]
            try:
                subject = subject_for(env)
            except Exception:
                subject = "(invalid)"
            row = message_row(subject, r["pk"], r["received_at"], json.dumps(env).encode())
            if subject_matches(pattern, subject):
                rows.append(row)
                if len(rows) >= limit:
                    break
        if len(batch) < 200:
            if len(rows) < limit:
                cursor = None
            break
    return {"rows": rows, "next_before": cursor}


def annotate(conn: psycopg.Connection, rows: list[dict[str, Any]]) -> None:
    """Add what happened to each event in the knowledge core: stored, job status, resulting document."""
    keys = [(r["source"], r["id"]) for r in rows if r["source"] and r["id"]]
    if not keys:
        return
    found = conn.execute(
        """
        SELECT e.source, e.id, e.pk,
               (SELECT j.status FROM jobs j WHERE j.event_pk = e.pk ORDER BY j.id DESC LIMIT 1) AS job_status,
               (SELECT j.last_error FROM jobs j WHERE j.event_pk = e.pk ORDER BY j.id DESC LIMIT 1) AS job_error,
               (SELECT d.id FROM documents d WHERE d.event_pk = e.pk LIMIT 1) AS doc_id
        FROM events e
        WHERE (e.source, e.id) IN (SELECT * FROM unnest(%s::text[], %s::text[]))
        """,
        ([k[0] for k in keys], [k[1] for k in keys]),
    ).fetchall()
    by_key = {(f["source"], f["id"]): f for f in found}
    for r in rows:
        f = by_key.get((r["source"], r["id"]))
        r["stored"] = f is not None
        r["job_status"] = f["job_status"] if f else None
        r["job_error"] = f["job_error"] if f else None
        r["doc_id"] = f["doc_id"] if f else None


def recent_stats(conn: psycopg.Connection) -> dict[str, Any]:
    r = conn.execute(
        """
        SELECT count(*) FILTER (WHERE received_at > now() - interval '1 minute') AS last_minute,
               count(*) FILTER (WHERE received_at > now() - interval '1 hour') AS last_hour,
               count(*) FILTER (WHERE received_at > now() - interval '1 day') AS last_day,
               max(received_at) AS latest
        FROM events
        """
    ).fetchone()
    by_source = conn.execute(
        "SELECT envelope->>'source' AS source, count(*) AS n, max(received_at) AS latest FROM events "
        "WHERE received_at > now() - interval '7 days' GROUP BY 1 ORDER BY n DESC LIMIT 15"
    ).fetchall()
    policy_view = conn.execute(
        "SELECT substr(source, 7) AS app, coalesce(tier, 'before policy') AS tier, count(*) AS n, max(received_at) AS latest "
        "FROM events WHERE received_at > now() - interval '30 days' GROUP BY 1, 2 ORDER BY 1, 2"
    ).fetchall()
    dead = conn.execute("SELECT id, received_at, subject, error, left(payload, 2000) AS payload FROM dead_letters "
                        "ORDER BY id DESC LIMIT 20").fetchall()
    return {**dict(r), "by_source": by_source, "dead_letters": dead, "policy_view": policy_view}


async def live(nc, pattern: str, request, heartbeat: float = 15.0):
    """Server-sent events: one `message` per bus message matching `pattern`."""
    queue: asyncio.Queue = asyncio.Queue(maxsize=500)

    async def on_msg(msg):
        try:
            queue.put_nowait(msg)
        except asyncio.QueueFull:
            pass  # a slow browser drops messages rather than holding memory

    sub = await nc.subscribe(pattern, cb=on_msg)
    try:
        yield "retry: 3000\n\n"
        while True:
            if await request.is_disconnected():
                break
            try:
                msg = await asyncio.wait_for(queue.get(), timeout=heartbeat)
            except asyncio.TimeoutError:
                yield ": keep-alive\n\n"
                continue
            row = message_row(msg.subject, None, datetime.now(timezone.utc), msg.data)
            row["time"] = row["time"].isoformat()
            yield f"data: {json.dumps(row, default=str)}\n\n"
    finally:
        await sub.unsubscribe()
