"""Intake and processing (event-bus.md §7.2, knowledge-store.md §6).

Phase 1, intake: store the envelope in `events` and queue a job, in one transaction.
Phase 2, processing: a worker takes a job, runs the handler for the event type, then chunks,
embeds, extracts, and writes the document, chunks, embeddings and triples in one transaction.
"""

from __future__ import annotations

import asyncio
import json
import logging
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Awaitable, Callable
from urllib.parse import unquote, urlparse

import psycopg
from psycopg.types.json import Jsonb

from . import attachments as att_mod
from . import chunking, db, entities, events, extract, graph
from . import policy as policy_mod
from .config import Settings
from .inbox import CAPTURE_PREFIX, parse_capture
from .models import Models
from .vocab import iri, new_id

log = logging.getLogger(__name__)

MAX_ATTEMPTS = 5
BACKOFF = [10, 60, 300, 1800]
CORE_SOURCE = "/apps/core"


# -- phase 1 ------------------------------------------------------------------------------------


def intake(conn: psycopg.Connection, ev: dict[str, Any], pol: policy_mod.Policy | None = None) -> int | None:
    """Apply the ingest policy to one validated envelope: drop it (ignore), store it (log), or store
    it and queue a job (index, extract). Returns the job id, or None if nothing was queued. Commits."""
    decision = (pol or policy_mod.load()).decide(ev)
    if decision.tier == "ignore":
        from .system import bump

        with conn.transaction():
            bump(conn, "events ignored by policy")
        return None
    with conn.transaction():
        row = conn.execute(
            "INSERT INTO events (source, id, type, time, envelope, tier, digest) VALUES (%s, %s, %s, %s, %s, %s, %s) "
            "ON CONFLICT (source, id) DO NOTHING RETURNING pk",
            (ev["source"], ev["id"], ev["type"], events.parse_time(ev), Jsonb(ev), decision.tier, decision.digest),
        ).fetchone()
        if row is None or decision.tier == "log":
            return None
        job = conn.execute("INSERT INTO jobs (event_pk) VALUES (%s) RETURNING id", (row["pk"],)).fetchone()
    return job["id"]  # type: ignore[index]


def dead_letter(conn: psycopg.Connection, subject: str | None, payload: bytes, error: str) -> None:
    with conn.transaction():
        conn.execute(
            "INSERT INTO dead_letters (subject, payload, error) VALUES (%s, %s, %s)",
            (subject, payload.decode("utf-8", errors="replace"), error),
        )


# -- handlers -----------------------------------------------------------------------------------


@dataclass
class DocInput:
    source_key: str
    kind: str
    title: str
    body: str
    created_at: datetime | None
    sensitivity: str
    app_id: str | None
    content_uri: str | None = None
    topic_hints: list[str] = field(default_factory=list)
    metadata: dict[str, Any] = field(default_factory=dict)
    attachments: list[att_mod.AttachmentData] = field(default_factory=list)


def _sensitivity(ev: dict[str, Any]) -> str:
    s = ev.get("sensitivity")
    return s if s in events.SENSITIVITY else "personal"


def _read_markdown(ev: dict[str, Any], settings: Settings) -> str:
    data = ev.get("data") or {}
    if isinstance(data.get("markdown"), str):
        return data["markdown"]
    # By reference: prefer the inbox-relative path (works inside containers), then the file URI.
    candidates: list[Path] = []
    if settings.inbox_dir and data.get("path"):
        candidates.append(settings.inbox_dir / data["path"])
    uri = (data.get("content") or {}).get("uri")
    if uri and uri.startswith("file://"):
        candidates.append(Path(unquote(urlparse(uri).path)))
    for p in candidates:
        try:
            return p.read_text(encoding="utf-8")
        except OSError:
            continue
    raise FileNotFoundError(f"capture content not available: {candidates}")


def _load_attachments(ev: dict[str, Any], cap, settings: Settings) -> list[att_mod.AttachmentData]:
    data = ev.get("data") or {}
    listed = [a.get("path") for a in data.get("attachments") or [] if isinstance(a, dict) and a.get("path")]
    note_rel = Path(data["path"]).parent if data.get("path") else Path(".")
    if not listed:
        listed = [str(note_rel / a) for a in cap.attachments]
    # Where the inbox is: the configured folder, or the folder the note's file:// URI points into.
    root = settings.inbox_dir
    uri = (data.get("content") or {}).get("uri")
    if root is None and uri and uri.startswith("file://") and data.get("path"):
        note_file = Path(unquote(urlparse(uri).path))
        root = note_file.parents[len(Path(data["path"]).parts) - 1]
    out = []
    for rel in listed:
        if Path(rel).is_absolute() or ".." in Path(rel).parts:
            continue
        if root is None:
            out.append(att_mod.AttachmentData(name=Path(rel).name, source_path=rel, error="inbox folder not configured"))
            continue
        out.append(att_mod.load(root / rel, rel, settings.blob_dir))
    return out


def handle_capture(ev: dict[str, Any], settings: Settings) -> DocInput:
    text = _read_markdown(ev, settings)
    cap = parse_capture(text)
    data = ev.get("data") or {}
    key = cap.capture_id or data.get("capture_id") or data.get("path") or ev["id"]
    sens = cap.front.get("sensitivity") if cap.front.get("sensitivity") in events.SENSITIVITY else _sensitivity(ev)
    meta = {
        k: v for k, v in cap.front.items()
        if k in {"source", "duration_seconds", "device", "capture_app", "summary_model", "wakari_format"}
    }
    if data.get("path"):
        meta["inbox_path"] = data["path"]
    meta["sections"] = list(cap.sections.keys())
    return DocInput(
        source_key=f"capture:{key}",
        kind="capture",
        title=cap.title,
        body=cap.body_text(),
        created_at=cap.started or events.parse_time(ev),
        sensitivity=sens,
        app_id=events.app_id_of(ev["source"]),
        content_uri=(data.get("content") or {}).get("uri"),
        topic_hints=[cap.topic] if cap.topic else [],
        metadata=json.loads(json.dumps(meta, default=str)),
        attachments=_load_attachments(ev, cap, settings),
    )


def _flatten(data: Any, prefix: str = "") -> list[str]:
    if isinstance(data, dict):
        out: list[str] = []
        for k, v in data.items():
            out += _flatten(v, f"{prefix}{k}.")
        return out
    if isinstance(data, list):
        out = []
        for i, v in enumerate(data[:50]):
            out += _flatten(v, f"{prefix}{i}.")
        return out
    return [f"{prefix.rstrip('.')}: {data}"]


def handle_generic(ev: dict[str, Any], settings: Settings) -> DocInput:
    """Any third-party event: an observation linked to its app (event-bus.md §7.3)."""
    data = ev.get("data")
    if isinstance(data, dict) and isinstance(data.get("text"), str) and data["text"].strip():
        body = data["text"].strip()
    elif isinstance(data, (dict, list)):
        body = "\n".join(_flatten(data))
    else:
        body = str(data or "")
    title = None
    if isinstance(data, dict):
        title = data.get("title") or data.get("name")
    if not title:
        title = body.splitlines()[0][:80] if body else ev["type"]
    hints = [ev["topichint"]] if isinstance(ev.get("topichint"), str) else []
    url = data.get("url") if isinstance(data, dict) else None
    url = url if isinstance(url, str) and url.startswith(("http://", "https://")) else None
    return DocInput(
        source_key=f"event:{ev['source']}:{ev['id']}",
        kind="observation",
        title=str(title),
        body=body,
        created_at=events.parse_time(ev),
        sensitivity=_sensitivity(ev),
        app_id=events.app_id_of(ev["source"]),
        topic_hints=hints,
        content_uri=url,
        metadata={"type": ev["type"], "subject": ev.get("subject"), **({"url": url} if url else {})},
    )


def handler_for(ev_type: str) -> Callable[[dict[str, Any], Settings], DocInput]:
    if ev_type.startswith(CAPTURE_PREFIX):
        return handle_capture
    return handle_generic


# -- phase 2 ------------------------------------------------------------------------------------


@dataclass
class Processed:
    doc_id: str
    chunks: int
    topics: list[str]
    people: list[str]
    corrections: list[str] = field(default_factory=list)
    skipped: bool = False


async def process_event(conn: psycopg.Connection, settings: Settings, models: Models, event_pk: int) -> Processed:
    row = conn.execute("SELECT pk, envelope FROM events WHERE pk = %s", (event_pk,)).fetchone()
    if row is None:
        raise LookupError(f"event {event_pk} not found")
    conn.commit()  # don't hold a transaction open across model calls
    ev = row["envelope"]
    decision = policy_mod.load(settings.config_dir).decide(ev)
    if decision.tier in ("ignore", "log"):
        # The policy changed since intake (e.g. when re-processing): nothing to index.
        return Processed(doc_id="", chunks=0, topics=[], people=[], skipped=True)
    doc_in = handler_for(ev["type"])(ev, settings)
    if policy_mod.SENSITIVITY_ORDER[decision.sensitivity] > policy_mod.SENSITIVITY_ORDER.get(doc_in.sensitivity, 1):
        doc_in.sensitivity = decision.sensitivity
    if decision.topic and decision.topic not in doc_in.topic_hints:
        doc_in.topic_hints.append(decision.topic)
    return await index_document(conn, settings, models, doc_in, event_pk, decision.tier == "extract")


async def index_document(conn: psycopg.Connection, settings: Settings, models: Models, doc_in: DocInput,
                         event_pk: int | None, do_extract: bool = True) -> Processed:
    """Chunk, embed, optionally extract, and write one document with its chunks and triples."""

    texts = chunking.chunk_text(doc_in.body, settings.chunk_tokens, settings.chunk_overlap) if doc_in.body.strip() else []
    owners: list[int | None] = [None] * len(texts)  # which attachment each chunk came from
    for i, a in enumerate(doc_in.attachments):
        if a.text.strip():
            parts = chunking.chunk_text(a.text, settings.chunk_tokens, settings.chunk_overlap)
            texts += [f"[Attachment: {a.name}]\n{t}" for t in parts]
            owners += [i] * len(parts)
    vectors = await models.embedder.embed(texts) if texts else []
    extract_text = doc_in.body + "".join(
        f"\n\n## Attachment: {a.name}\n\n{a.text}" for a in doc_in.attachments if a.text.strip()
    )

    ex = extract.Extraction()
    extractor = models.extractor_for(doc_in.sensitivity) if do_extract else None
    known: list[dict[str, Any]] = []
    owner = None
    if extractor is not None and extract_text.strip():
        with conn.transaction():
            entities.ensure_owner(conn, settings.owner_name)
        labels = graph.topic_labels(conn)
        known = entities.known(conn)
        owner = entities.owner(conn)
        conn.commit()
        context = (f"This is an event from the owner's app \"{doc_in.app_id}\" ({doc_in.metadata.get('type', '')}): "
                   "it records the owner's own activity.\n\n") if doc_in.kind == "observation" else ""
        ex = await extract.extract(extractor, doc_in.title, extract_text, labels, known, owner[1] if owner else None,
                                   context)

    with conn.transaction():
        existing = conn.execute(
            "SELECT id, event_pk FROM documents WHERE source_key = %s FOR UPDATE", (doc_in.source_key,)
        ).fetchone()
        if existing and event_pk is not None and existing["event_pk"] is not None and existing["event_pk"] > event_pk:
            # A newer version of this item is already indexed (e.g. when re-processing history).
            log.info("event %s superseded by %s for %s; skipped", event_pk, existing["event_pk"], doc_in.source_key)
            return Processed(doc_id=existing["id"], chunks=0, topics=[], people=[], skipped=True)
        doc_id = existing["id"] if existing else new_id()
        if existing:
            graph.drop_document_graphs(conn, iri("doc", doc_id))
            conn.execute("DELETE FROM chunks WHERE document_id = %s", (doc_id,))
            conn.execute("DELETE FROM attachments WHERE document_id = %s", (doc_id,))
            conn.execute(
                "UPDATE documents SET event_pk=%s, kind=%s, title=%s, body=%s, content_uri=%s, sensitivity=%s, "
                "created_at=%s, ingested_at=now(), metadata=%s WHERE id=%s",
                (event_pk, doc_in.kind, doc_in.title, doc_in.body, doc_in.content_uri, doc_in.sensitivity,
                 doc_in.created_at, Jsonb(doc_in.metadata), doc_id),
            )
        else:
            conn.execute(
                "INSERT INTO documents (id, source_key, event_pk, kind, title, body, content_uri, sensitivity, created_at, metadata) "
                "VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s,%s)",
                (doc_id, doc_in.source_key, event_pk, doc_in.kind, doc_in.title, doc_in.body, doc_in.content_uri,
                 doc_in.sensitivity, doc_in.created_at, Jsonb(doc_in.metadata)),
            )
        chunk_ids = [new_id() for _ in texts]
        att_ids = [new_id() for _ in doc_in.attachments]
        with conn.cursor() as cur:
            cur.executemany(
                "INSERT INTO attachments (id, document_id, position, name, source_path, sha256, bytes, mediatype, "
                "blob_path, text, extract_method, error) VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s)",
                [(aid, doc_id, i, a.name, a.source_path, a.sha256, a.bytes, a.mediatype, a.blob_path, a.text,
                  a.method, a.error) for i, (aid, a) in enumerate(zip(att_ids, doc_in.attachments))],
            )
            cur.executemany(
                "INSERT INTO chunks (id, document_id, position, text, sensitivity, attachment_id) VALUES (%s,%s,%s,%s,%s,%s)",
                [(cid, doc_id, i, t, doc_in.sensitivity, att_ids[o] if o is not None else None)
                 for i, (cid, t, o) in enumerate(zip(chunk_ids, texts, owners))],
            )
            if vectors:
                cur.executemany(
                    "INSERT INTO chunk_embeddings (chunk_id, model, embedding) VALUES (%s, %s, %s::vector)",
                    [(cid, models.embedder.name, _vec(v)) for cid, v in zip(chunk_ids, vectors)],
                )
        if vectors:
            db.ensure_vector_index(conn, models.embedder.name, len(vectors[0]))
        graph.write_structure(conn, graph.DocFacts(
            doc_id=doc_id, kind=doc_in.kind, title=doc_in.title, created_at=doc_in.created_at,
            sensitivity=doc_in.sensitivity, app_id=doc_in.app_id, chunk_ids=chunk_ids,
            source_uri=doc_in.content_uri,
            attachments=[graph.AttachmentFacts(aid, a.name, a.mediatype, a.bytes, a.sha256)
                         for aid, a in zip(att_ids, doc_in.attachments)],
            chunk_attachments=[att_ids[o] if o is not None else None for o in owners],
        ))
        resolver = entities.Resolver(conn, known, owner[0] if owner else entities.ensure_owner(conn, settings.owner_name))
        graph.write_extraction(conn, doc_id, ex, doc_in.topic_hints, resolver, doc_in.kind)
        changes = entities.apply_corrections(conn, iri("doc", doc_id), doc_id, ex, resolver)
        if existing:
            entities.gc(conn)  # entities only the previous version of this note referred to
    return Processed(doc_id=doc_id, chunks=len(texts), topics=[*doc_in.topic_hints, *ex.topics],
                     people=[p.name for p in ex.people], corrections=changes)


def _vec(v: list[float]) -> str:
    return "[" + ",".join(f"{x:.7g}" for x in v) + "]"


def claim_job(conn: psycopg.Connection) -> dict[str, Any] | None:
    with conn.transaction():
        return conn.execute(
            """
            UPDATE jobs SET status='running', attempts=attempts+1, updated_at=now()
            WHERE id = (
              SELECT id FROM jobs
              WHERE (status='queued' AND run_after <= now())
                 OR (status='running' AND updated_at < now() - interval '30 minutes')
              ORDER BY id LIMIT 1 FOR UPDATE SKIP LOCKED
            ) RETURNING id, event_pk, attempts
            """
        ).fetchone()


def finish_job(conn: psycopg.Connection, job_id: int, error: str | None, attempts: int) -> None:
    with conn.transaction():
        if error is None:
            conn.execute("UPDATE jobs SET status='done', last_error=NULL, updated_at=now() WHERE id=%s", (job_id,))
        elif attempts >= MAX_ATTEMPTS:
            conn.execute("UPDATE jobs SET status='failed', last_error=%s, updated_at=now() WHERE id=%s", (error, job_id))
        else:
            delay = BACKOFF[min(attempts - 1, len(BACKOFF) - 1)]
            conn.execute(
                "UPDATE jobs SET status='queued', last_error=%s, run_after=now() + make_interval(secs => %s), "
                "updated_at=now() WHERE id=%s",
                (error, delay, job_id),
            )


OnIndexed = Callable[[Processed], Awaitable[None]]


async def run_one(conn: psycopg.Connection, settings: Settings, models: Models, on_indexed: OnIndexed | None = None) -> bool:
    job = claim_job(conn)
    if job is None:
        return False
    try:
        result = await process_event(conn, settings, models, job["event_pk"])
    except Exception as e:  # noqa: BLE001 - every failure is recorded and retried
        if conn.info.transaction_status != psycopg.pq.TransactionStatus.IDLE:
            conn.rollback()
        log.warning("job %s failed (attempt %s): %s", job["id"], job["attempts"], e, exc_info=log.isEnabledFor(logging.DEBUG))
        finish_job(conn, job["id"], f"{type(e).__name__}: {e}", job["attempts"])
        return True
    finish_job(conn, job["id"], None, job["attempts"])
    if result.skipped:
        return True
    log.info("indexed doc %s: %d chunks, topics=%s, people=%s%s", result.doc_id, result.chunks, result.topics, result.people,
             f", corrections={result.corrections}" if result.corrections else "")
    if on_indexed is not None:
        try:
            await on_indexed(result)
        except Exception:
            log.exception("publishing indexed event failed")
    return True


async def worker(settings: Settings, models: Models, stop: asyncio.Event, on_indexed: OnIndexed | None = None) -> None:
    conn = db.connect(settings.database_url)
    try:
        while not stop.is_set():
            did = await run_one(conn, settings, models, on_indexed)
            if not did:
                try:
                    await asyncio.wait_for(stop.wait(), timeout=2)
                except asyncio.TimeoutError:
                    pass
    finally:
        conn.close()


def requeue_all(conn: psycopg.Connection) -> int:
    """Re-process every stored event (e.g. after switching the embedding or extraction model)."""
    with conn.transaction():
        cur = conn.execute(
            "INSERT INTO jobs (event_pk) SELECT pk FROM events e WHERE e.source <> %s "
            "AND coalesce(e.envelope->>'retention', 'keep') <> 'ephemeral'",
            (CORE_SOURCE,),
        )
        return cur.rowcount
