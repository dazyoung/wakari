"""CloudEvents 1.0 envelopes and Wakari subjects (event-bus.md §3 and §4)."""

from __future__ import annotations

import json
import re
from datetime import datetime, timezone
from typing import Any

from ulid import ULID

MAX_EVENT_BYTES = 256 * 1024
APP_ID = re.compile(r"^[a-z0-9][a-z0-9-]{0,31}$")
SOURCE = re.compile(r"^/apps/([a-z0-9][a-z0-9-]{0,31})$")
TYPE = re.compile(r"^[A-Za-z0-9-]+(\.[A-Za-z0-9_-]+)+\.v[0-9]+$")
SENSITIVITY = {"public", "personal", "private"}
REQUIRED = ("specversion", "id", "source", "type")


class InvalidEvent(ValueError):
    def __init__(self, field: str, message: str):
        super().__init__(f"{field}: {message}")
        self.field = field
        self.message = message


def app_id_of(source: str) -> str:
    m = SOURCE.match(source or "")
    if not m:
        raise InvalidEvent("source", "must be /apps/<app-id> (lowercase a-z0-9-, max 32 chars)")
    return m.group(1)


def subject_for(ev: dict[str, Any]) -> str:
    """wakari.evt.<app-id>.<entity>.<verb>, derived from source and type."""
    app = app_id_of(ev["source"])
    parts = ev["type"].split(".")
    if len(parts) < 3:
        raise InvalidEvent("type", "must be <reverse-dns>.<entity>.<verb>.v<N>")
    entity, verb = parts[-3], parts[-2]
    clean = re.compile(r"[^A-Za-z0-9_-]")
    return f"wakari.evt.{app}.{clean.sub('_', entity)}.{clean.sub('_', verb)}"


def fill_defaults(ev: dict[str, Any], app_id: str | None = None) -> dict[str, Any]:
    """Gateway conveniences (event-bus.md §5.1): id, time and source when missing."""
    ev = dict(ev)
    ev.setdefault("specversion", "1.0")
    if not ev.get("id"):
        ev["id"] = str(ULID())
    if not ev.get("time"):
        ev["time"] = datetime.now(timezone.utc).isoformat().replace("+00:00", "Z")
    if not ev.get("source") and app_id:
        ev["source"] = f"/apps/{app_id}"
    if "data" in ev and "datacontenttype" not in ev:
        ev["datacontenttype"] = "application/json"
    return ev


def validate(ev: Any) -> dict[str, Any]:
    if not isinstance(ev, dict):
        raise InvalidEvent("envelope", "must be a JSON object")
    for f in REQUIRED:
        if not isinstance(ev.get(f), str) or not ev[f]:
            raise InvalidEvent(f, "required string attribute")
    if ev["specversion"] != "1.0":
        raise InvalidEvent("specversion", 'must be "1.0"')
    app_id_of(ev["source"])
    if not TYPE.match(ev["type"]):
        raise InvalidEvent("type", "must look like org.example.app.entity.verb.v1")
    if len(ev["id"]) > 128:
        raise InvalidEvent("id", "max 128 characters")
    if "time" in ev and ev["time"] is not None:
        try:
            datetime.fromisoformat(str(ev["time"]).replace("Z", "+00:00"))
        except ValueError:
            raise InvalidEvent("time", "must be RFC 3339") from None
    sens = ev.get("sensitivity")
    if sens is not None and sens not in SENSITIVITY:
        raise InvalidEvent("sensitivity", "must be public, personal or private")
    if ev.get("retention") not in (None, "keep", "ephemeral"):
        raise InvalidEvent("retention", "must be keep or ephemeral")
    if len(encode(ev)) > MAX_EVENT_BYTES:
        raise InvalidEvent("data", f"event larger than {MAX_EVENT_BYTES} bytes; send content by reference")
    return ev


def encode(ev: dict[str, Any]) -> bytes:
    return json.dumps(ev, ensure_ascii=False, separators=(",", ":")).encode("utf-8")


def parse_time(ev: dict[str, Any]) -> datetime | None:
    t = ev.get("time")
    if not t:
        return None
    try:
        d = datetime.fromisoformat(str(t).replace("Z", "+00:00"))
    except ValueError:
        return None
    return d if d.tzinfo else d.replace(tzinfo=timezone.utc)
