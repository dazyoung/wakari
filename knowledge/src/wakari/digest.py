"""Weekly digests: log-tier events rolled into one document per app, digest group and ISO week.

Busy activity (workouts, practice days, chapters read) is worth remembering as a week, not as
hundreds of separate documents. Each digest is an ordinary document with a stable key
`digest:<app>:<group>:<iso-week>`, so rebuilding a week (when late events arrive) replaces it.
Its text is built from each event's one-line `text`, with the event's `url` as a link back.
"""

from __future__ import annotations

import asyncio
import logging
from datetime import date, datetime, time, timedelta, timezone
from typing import Any
from zoneinfo import ZoneInfo

import psycopg

from . import db, events, pipeline
from . import policy as policy_mod
from .config import Settings
from .models import Models

log = logging.getLogger(__name__)


def week_of(d: date) -> tuple[str, date]:
    y, w, _ = d.isocalendar()
    monday = d - timedelta(days=d.weekday())
    return f"{y}-W{w:02d}", monday


def _week_bounds(week: str, tz: ZoneInfo) -> tuple[datetime, datetime]:
    y, w = week.split("-W")
    monday = date.fromisocalendar(int(y), int(w), 1)
    start = datetime.combine(monday, time.min, tz)
    return start, start + timedelta(days=7)


def due(conn: psycopg.Connection, settings: Settings, include_current: bool = False) -> list[dict[str, Any]]:
    """Digests whose week has ended (or any week, with include_current) and that are missing or stale."""
    tz = settings.timezone
    rows = conn.execute(
        """
        SELECT substr(e.source, 7) AS app, e.digest,
               to_char(coalesce(e.time, e.received_at) AT TIME ZONE %(tz)s, 'IYYY-"W"IW') AS week,
               count(*) AS n, max(e.pk) AS last_pk
        FROM events e WHERE e.tier = 'log' AND e.digest IS NOT NULL
        GROUP BY 1, 2, 3
        """,
        {"tz": tz},
    ).fetchall()
    built = {r["source_key"]: r for r in conn.execute("SELECT source_key, event_count, last_event_pk FROM digests").fetchall()}
    current, _ = week_of(datetime.now(ZoneInfo(tz)).date())
    out = []
    for r in rows:
        if r["week"] >= current and not include_current:
            continue
        key = f"digest:{r['app']}:{r['digest']}:{r['week']}"
        b = built.get(key)
        if b and b["event_count"] == r["n"] and b["last_event_pk"] == r["last_pk"]:
            continue
        out.append({**r, "key": key})
    return sorted(out, key=lambda r: (r["week"], r["app"], r["digest"]))


def _title(app: str, group: str, monday: date) -> str:
    name = app.replace("-", " ").title()
    what = "" if group == app else f" {group.replace('-', ' ')}"
    return f"{name}{what} digest, week of {monday:%-d %b %Y}"


def render(app: str, group: str, week: str, rows: list[dict[str, Any]], tz: ZoneInfo) -> tuple[str, str]:
    start, _ = _week_bounds(week, tz)
    title = _title(app, group, start.date())
    lines = [f"# {title}", "", f"{len(rows)} event{'s' if len(rows) != 1 else ''} from {app}, {week}."]
    day = None
    for r in rows:
        ev = r["envelope"]
        when = (events.parse_time(ev) or r["received_at"]).astimezone(tz)
        if when.date() != day:
            day = when.date()
            lines += ["", f"## {day:%A %-d %b}", ""]
        data = ev.get("data") if isinstance(ev.get("data"), dict) else {}
        text = (data.get("text") or ev["type"]).strip().splitlines()[0][:300]
        url = data.get("url") if isinstance(data.get("url"), str) and data["url"].startswith(("http://", "https://")) else None
        lines.append(f"- {when:%H:%M} {text}" + (f" ([open]({url}))" if url else ""))
    return title, "\n".join(lines) + "\n"


async def build(conn: psycopg.Connection, settings: Settings, models: Models, app: str, group: str, week: str) -> str | None:
    tz = ZoneInfo(settings.timezone)
    start, end = _week_bounds(week, tz)
    rows = conn.execute(
        "SELECT pk, received_at, envelope FROM events WHERE tier = 'log' AND digest = %s AND source = %s "
        "AND coalesce(time, received_at) >= %s AND coalesce(time, received_at) < %s ORDER BY coalesce(time, received_at), pk",
        (group, f"/apps/{app}", start, end),
    ).fetchall()
    conn.commit()
    if not rows:
        return None
    pol = policy_mod.load(settings.config_dir)
    decisions = [pol.decide(r["envelope"]) for r in rows]
    sensitivity = max((d.sensitivity for d in decisions), key=lambda s: policy_mod.SENSITIVITY_ORDER[s])
    digest_tier = "extract" if any(d.digest_tier == "extract" for d in decisions) else "index"
    topics = list(dict.fromkeys(d.topic for d in decisions if d.topic))
    title, body = render(app, group, week, rows, tz)
    key = f"digest:{app}:{group}:{week}"
    doc_in = pipeline.DocInput(
        source_key=key, kind="digest", title=title, body=body, created_at=min(end, datetime.now(timezone.utc)),
        sensitivity=sensitivity, app_id=app, topic_hints=topics,
        metadata={"digest": group, "week": week, "event_count": len(rows),
                  "events": [r["envelope"]["id"] for r in rows][:500]},
    )
    result = await pipeline.index_document(conn, settings, models, doc_in, None, digest_tier == "extract")
    with conn.transaction():
        conn.execute(
            "INSERT INTO digests (source_key, app, digest, week, document_id, event_count, last_event_pk) "
            "VALUES (%s,%s,%s,%s,%s,%s,%s) ON CONFLICT (source_key) DO UPDATE SET document_id = EXCLUDED.document_id, "
            "event_count = EXCLUDED.event_count, last_event_pk = EXCLUDED.last_event_pk, built_at = now()",
            (key, app, group, week, result.doc_id, len(rows), max(r["pk"] for r in rows)),
        )
    log.info("built %s: %d events, %s", key, len(rows), digest_tier)
    return result.doc_id


async def run_due(conn: psycopg.Connection, settings: Settings, models: Models, include_current: bool = False) -> list[str]:
    built = []
    for d in due(conn, settings, include_current):
        conn.commit()
        doc_id = await build(conn, settings, models, d["app"], d["digest"], d["week"])
        if doc_id:
            built.append(d["key"])
    return built


async def loop(settings: Settings, models: Models, stop: asyncio.Event, interval: float = 1800) -> None:
    """Build digests for weeks that have ended, and rebuild any that got late events."""
    conn = db.connect(settings.database_url)
    try:
        while not stop.is_set():
            try:
                await run_due(conn, settings, models)
            except Exception:
                log.exception("digest run failed")
                try:
                    conn.rollback()
                except Exception:
                    pass
            try:
                await asyncio.wait_for(stop.wait(), timeout=interval)
            except asyncio.TimeoutError:
                pass
    finally:
        conn.close()
