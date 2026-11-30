"""POST /api/capture: save a text capture from another device (e.g. an iOS Shortcut using Apple's
dictation) as a Wakari Capture note in the inbox, so it flows through the same pipeline and shows
up in Capture's History like any other note.

Auth is a per-device bearer token; only its SHA-256 is configured (WAKARI_CAPTURE_TOKENS,
`device:sha256` pairs, created with `wakari capture add-device <name>`).
"""

from __future__ import annotations

import hmac
import json
import logging
import re
import uuid
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from starlette.requests import Request
from starlette.responses import JSONResponse, PlainTextResponse

from ..config import Settings
from ..gateway import hash_token
from ..models import ChatModel

log = logging.getLogger("wakari.web.capture")

MAX_BODY = 200_000
SUMMARY_SYSTEM = """Summarise this voice note for its author in 1 to 3 short sentences, then list any
actions or follow-ups as bullet points if there are some. Plain Markdown, no heading."""


def device_for(tokens: dict[str, str], header: str | None) -> str | None:
    if not header or not header.lower().startswith("bearer "):
        return None
    digest = hash_token(header[7:].strip())
    for device, expected in tokens.items():
        if hmac.compare_digest(digest, expected):
            return device
    return None


def _yaml(s: str) -> str:
    return json.dumps(s, ensure_ascii=False)


def slug(text: str, max_len: int = 40) -> str:
    s = re.sub(r"[^a-z0-9]+", "-", text.lower()).strip("-")
    return s[:max_len].rstrip("-")


def render_note(text: str, *, title: str | None, topic: str | None, notes: str | None, summary: str | None,
                device: str, when: datetime, capture_id: str) -> str:
    started = when.astimezone(timezone.utc).isoformat(timespec="seconds").replace("+00:00", "Z")
    front = [
        "---",
        "wakari_format: 1",
        f"id: {capture_id}",
        "source: shortcut",
        "status: inbox",
        f"started: {started}",
        f"ended: {started}",
    ]
    if topic:
        front.append(f"topic: {_yaml(topic)}")
    front += [f"device: {_yaml(device)}", 'capture_app: "wakari-capture-api/1"']
    if summary:
        front.append('summary_model: "wakari"')
    front.append("---")
    heading = title or topic or f"Note – {when.astimezone(timezone.utc):%-d %b %Y, %H:%M}"
    body = [f"# {heading}", "", "## Transcript", "", text.strip()]
    if notes and notes.strip():
        body += ["", "## Notes", "", notes.strip()]
    if summary:
        body += ["", "## Summary", "", summary.strip()]
    return "\n".join(front) + "\n\n" + "\n".join(body) + "\n"


async def handle(request: Request, settings: Settings, chat: ChatModel | None, track) -> Any:
    device = device_for(settings.capture_tokens, request.headers.get("authorization"))
    if device is None:
        return JSONResponse({"error": "missing or unknown device token"}, status_code=401)
    if settings.capture_inbox_dir is None:
        return JSONResponse({"error": "capture is not enabled on this server (WAKARI_CAPTURE_INBOX_DIR)"}, status_code=503)
    body = await request.body()
    if len(body) > MAX_BODY:
        return JSONResponse({"error": "note too long"}, status_code=413)
    ctype = request.headers.get("content-type", "").split(";")[0].strip().lower()
    fields: dict[str, Any] = {}
    try:
        if ctype == "application/json":
            fields = json.loads(body or b"{}")
            if not isinstance(fields, dict):
                raise ValueError
        elif ctype in ("application/x-www-form-urlencoded", "multipart/form-data"):
            fields = {k: str(v) for k, v in (await request.form()).items()}
        else:
            fields = {"text": body.decode("utf-8", errors="replace")}
    except ValueError:
        return JSONResponse({"error": "body must be JSON, a form, or plain text"}, status_code=400)
    text = str(fields.get("text") or "").strip()
    if not text:
        return JSONResponse({"error": "text is required"}, status_code=400)
    title = str(fields.get("title") or "").strip()[:120] or None
    topic = str(fields.get("topic") or "").strip()[:80] or None
    notes = str(fields.get("notes") or "").strip() or None

    summary = None
    if chat is not None and str(fields.get("summary", "true")).lower() not in ("false", "0", "no"):
        try:
            summary = (await chat.complete(SUMMARY_SYSTEM, text, max_tokens=800)).strip() or None
        except Exception as e:  # the note matters more than its summary
            log.warning("summary failed: %s", e)

    when = datetime.now(timezone.utc)
    capture_id = str(uuid.uuid4())
    name_bits = [when.astimezone().strftime("%Y-%m-%d-%H%M%S"), "shortcut"]
    if topic or title:
        name_bits.append(slug(topic or title or ""))
    root: Path = settings.capture_inbox_dir
    path = root / ("-".join(b for b in name_bits if b) + ".md")
    n = 1
    while path.exists():
        n += 1
        path = root / ("-".join(b for b in name_bits if b) + f"-{n}.md")
    md = render_note(text, title=title, topic=topic, notes=notes, summary=summary, device=device, when=when,
                     capture_id=capture_id)
    tmp = path.with_name("." + path.name + ".tmp")  # the watcher ignores dot files
    tmp.write_text(md, encoding="utf-8")
    tmp.replace(path)
    await track("api capture")
    heading = md.split("\n# ", 1)[1].split("\n", 1)[0]
    result = {"ok": True, "id": capture_id, "file": path.name, "title": heading, "summary": summary}
    if "text/plain" in request.headers.get("accept", "") and "json" not in request.headers.get("accept", ""):
        return PlainTextResponse(f"Saved to Wakari: {heading}" + (f"\n\n{summary}" if summary else ""))
    return JSONResponse(result, status_code=201)
