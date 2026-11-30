"""Wakari Capture inbox files: parsing, and the watcher that turns new or changed files into events.

The file format is described in the repository README ("Inbox file format").
"""

from __future__ import annotations

import asyncio
import hashlib
import logging
import re
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Awaitable, Callable

import yaml

log = logging.getLogger(__name__)

MAX_INLINE_BYTES = 200_000  # keep events under the bus's 256 KB limit
CAPTURE_TYPE = "wakari.capture.created.v1"
CAPTURE_UPDATED_TYPE = "wakari.capture.updated.v1"
CAPTURE_PREFIX = "wakari.capture."
SETTLE_SECONDS = 45
CAPTURE_SOURCE = "/apps/capture"


@dataclass
class CaptureFile:
    front: dict[str, Any]
    title: str
    sections: dict[str, str] = field(default_factory=dict)  # "Transcript" -> text

    @property
    def capture_id(self) -> str | None:
        v = self.front.get("id")
        return str(v) if v else None

    @property
    def topic(self) -> str | None:
        v = self.front.get("topic")
        return str(v).strip() if v else None

    @property
    def attachments(self) -> list[str]:
        """Attachment paths from the front matter, relative to the note's folder."""
        v = self.front.get("attachments") or []
        if not isinstance(v, list):
            return []
        out = []
        for item in v:
            p = item.get("path") if isinstance(item, dict) else item
            if isinstance(p, str) and p.strip() and not p.startswith("/") and ".." not in Path(p).parts:
                out.append(p.strip())
        return out

    @property
    def started(self) -> datetime | None:
        return _as_datetime(self.front.get("started"))

    def body_text(self) -> str:
        """The text worth indexing: title plus every section except attachment lists."""
        parts = [f"# {self.title}"] if self.title else []
        for name, text in self.sections.items():
            if name.lower() == "attachments" or not text.strip():
                continue
            parts.append(f"## {name}\n\n{text.strip()}")
        return "\n\n".join(parts)


_FRONT = re.compile(r"\A---\s*\n(.*?)\n---\s*\n?", re.S)


def parse_capture(text: str) -> CaptureFile:
    front: dict[str, Any] = {}
    m = _FRONT.match(text)
    if m:
        loaded = yaml.safe_load(m.group(1))
        if isinstance(loaded, dict):
            front = loaded
        text = text[m.end():]
    title = ""
    sections: dict[str, str] = {}
    current: str | None = None
    buf: list[str] = []
    preamble: list[str] = []

    def flush() -> None:
        if current is not None:
            sections[current] = "\n".join(buf).strip()

    for line in text.splitlines():
        if line.startswith("# ") and not title and current is None:
            title = line[2:].strip()
            continue
        if line.startswith("## "):
            flush()
            current = line[3:].strip()
            buf = []
            continue
        (buf if current is not None else preamble).append(line)
    flush()
    if "\n".join(preamble).strip():
        sections = {"Text": "\n".join(preamble).strip(), **sections}
    if not title:
        title = str(front.get("topic") or "Untitled capture")
    return CaptureFile(front=front, title=title, sections=sections)


def _as_datetime(v: Any) -> datetime | None:
    if v is None:
        return None
    if isinstance(v, datetime):
        return v if v.tzinfo else v.replace(tzinfo=timezone.utc)
    try:
        d = datetime.fromisoformat(str(v).replace("Z", "+00:00"))
        return d if d.tzinfo else d.replace(tzinfo=timezone.utc)
    except ValueError:
        return None


def sha256(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def capture_event(path: Path, inbox_root: Path, data: bytes, updated: bool = False) -> dict[str, Any]:
    """A `wakari.capture.created.v1` CloudEvent for one inbox file.

    The Markdown is carried inline (when small enough) so the event in Postgres is a complete
    record and can be re-processed without the file. The event id is derived from the file's
    content, so re-publishing an unchanged file is de-duplicated, and an edited file (for example
    when Capture appends a summary) becomes a new event for the same capture.
    """
    digest = sha256(data)
    text = data.decode("utf-8", errors="replace")
    cap = parse_capture(text)
    rel = str(path.relative_to(inbox_root))
    stat_time = datetime.fromtimestamp(path.stat().st_mtime, tz=timezone.utc)
    when = cap.started or stat_time
    payload: dict[str, Any] = {
        "text": cap.title,
        "path": rel,
        "capture_id": cap.capture_id,
        "content": {
            "uri": path.resolve().as_uri(),
            "mediatype": "text/markdown",
            "sha256": digest,
            "bytes": len(data),
        },
    }
    note_dir = Path(rel).parent
    if cap.attachments:
        payload["attachments"] = [{"path": str(note_dir / a)} for a in cap.attachments]
    if len(data) <= MAX_INLINE_BYTES:
        payload["markdown"] = text
    ev: dict[str, Any] = {
        "specversion": "1.0",
        "id": f"capture-{(cap.capture_id or rel)}-{digest[:16]}",
        "source": CAPTURE_SOURCE,
        "type": CAPTURE_UPDATED_TYPE if updated else CAPTURE_TYPE,
        "subject": f"capture/{cap.capture_id or rel}",
        "time": when.astimezone(timezone.utc).isoformat().replace("+00:00", "Z"),
        "datacontenttype": "application/json",
        "data": payload,
    }
    if cap.topic:
        ev["topichint"] = cap.topic
    sens = cap.front.get("sensitivity")
    if sens in {"public", "personal", "private"}:
        ev["sensitivity"] = sens
    return ev


def scan(inbox_root: Path) -> list[Path]:
    if not inbox_root.is_dir():
        return []
    return sorted(
        p for p in inbox_root.rglob("*.md")
        if p.is_file() and not any(
            part.startswith(".") or part.endswith(".assets") for part in p.relative_to(inbox_root).parts[:-1]
        ) and not p.name.startswith(".")
    )


Publisher = Callable[[dict[str, Any]], Awaitable[None]]


async def watch_once(conn, inbox_root: Path, publish: Publisher, settle: float = SETTLE_SECONDS) -> int:
    """Publish events for files that are new or changed since the last scan. Returns how many.

    A file is only published once it has been unchanged for `settle` seconds. Capture writes a note
    when recording stops and rewrites it a few seconds later when the summary is added; waiting lets
    one event carry both. The first event for a file is `capture.created`, later edits are
    `capture.updated` (same capture id, so the same document is replaced)."""
    import time
    known = {
        r["path"]: r["sha256"]
        for r in (await (await conn.execute("SELECT path, sha256 FROM inbox_files")).fetchall())
    }
    sent = 0
    for path in scan(inbox_root):
        rel = str(path.relative_to(inbox_root))
        try:
            if settle and time.time() - path.stat().st_mtime < settle:
                continue  # still being written or about to get its summary
            data = path.read_bytes()
        except OSError as e:  # file vanished or is being written
            log.debug("skip %s: %s", path, e)
            continue
        digest = sha256(data)
        if known.get(rel) == digest:
            continue
        # A file still being written usually fails to parse its front matter; try next round.
        if data.startswith(b"---") and data.count(b"\n---") < 1:
            continue
        ev = capture_event(path, inbox_root, data, updated=rel in known)
        await publish(ev)
        await conn.execute(
            "INSERT INTO inbox_files (path, sha256) VALUES (%s, %s) "
            "ON CONFLICT (path) DO UPDATE SET sha256 = EXCLUDED.sha256, published_at = now()",
            (rel, digest),
        )
        await conn.commit()
        sent += 1
    return sent


async def watch(conn, inbox_root: Path, publish: Publisher, interval: float, stop: asyncio.Event,
                settle: float = SETTLE_SECONDS) -> None:
    log.info("watching inbox %s every %ss", inbox_root, interval)
    while not stop.is_set():
        try:
            n = await watch_once(conn, inbox_root, publish, settle)
            if n:
                log.info("published %d inbox file(s)", n)
        except Exception:  # keep watching whatever happens
            log.exception("inbox scan failed")
            try:
                await conn.rollback()
            except Exception:
                pass
        try:
            await asyncio.wait_for(stop.wait(), timeout=interval)
        except asyncio.TimeoutError:
            pass
