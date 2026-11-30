"""Retrieval: hybrid search, graph expansion and cited answers (knowledge-store.md §7)."""

from __future__ import annotations

import logging
import re
import time
from dataclasses import dataclass, field
from datetime import datetime

import psycopg
from psycopg import sql
from rdflib.namespace import DCTERMS

from .models import ChatModel, Embedder, Models
from .rdfstore import encode
from .vocab import SCHEMA, iri

log = logging.getLogger(__name__)

RRF_K = 60


@dataclass
class Hit:
    chunk_id: str
    doc_id: str
    title: str | None
    text: str
    created_at: datetime | None
    kind: str
    sensitivity: str
    attachment: str | None = None
    url: str | None = None
    score: float = 0.0
    via: list[str] = field(default_factory=list)  # "vector", "keyword", "graph"
    detail: dict = field(default_factory=dict)    # raw scores per method, for the prompt-chain view


_CHUNK_COLS = """c.id AS chunk_id, c.document_id AS doc_id, d.title, c.text, d.created_at, d.kind, c.sensitivity,
  (SELECT a.name FROM attachments a WHERE a.id = c.attachment_id) AS attachment, d.metadata->>'url' AS url"""


def _hit(r: dict) -> Hit:
    return Hit(chunk_id=r["chunk_id"], doc_id=r["doc_id"], title=r["title"], text=r["text"],
               created_at=r["created_at"], kind=r["kind"], sensitivity=r["sensitivity"], attachment=r["attachment"], url=r["url"])


def _vec(v: list[float]) -> str:
    return "[" + ",".join(f"{x:.7g}" for x in v) + "]"


def vector_search(conn: psycopg.Connection, model: str, qvec: list[float], k: int) -> list[Hit]:
    dim = len(qvec)
    q = sql.SQL(
        "SELECT {cols}, e.embedding::vector({dim}) <=> %s::vector({dim}) AS distance "
        "FROM chunk_embeddings e JOIN chunks c ON c.id = e.chunk_id "
        "JOIN documents d ON d.id = c.document_id WHERE e.model = {model} "
        "ORDER BY e.embedding::vector({dim}) <=> %s::vector({dim}) LIMIT %s"
    ).format(cols=sql.SQL(_CHUNK_COLS), model=sql.Literal(model), dim=sql.Literal(dim))
    hits = []
    for r in conn.execute(q, (_vec(qvec), _vec(qvec), k)).fetchall():
        h = _hit(r)
        h.detail["vector_distance"] = round(float(r["distance"]), 4)
        hits.append(h)
    return hits


STOPWORDS = set("""a about above after again all am an and any are as at be been before being below between both but
by can could did do does doing down during each few for from further had has have having he her here hers herself him
himself his how i if in into is it its itself just me more most my myself no nor not now of off on once only or other
our ours out over own same she should so some such than that the their theirs them then there these they this those
through to too under until up very was we were what when where which while who whom why will with would you your
yours tell show give find know anything something everything""".split())


def _terms(query: str) -> list[str]:
    words = [w.lower() for w in re.findall(r"\w+", query)]
    return list(dict.fromkeys(w for w in words if w not in STOPWORDS and len(w) > 1))[:12]


def keyword_search(conn: psycopg.Connection, query: str, k: int) -> list[Hit]:
    """Any of the question's content words (prefix match), ranked by how many and how often they occur.
    A plain AND of every word misses most natural questions ("tell me about the manga I have read")."""
    terms = _terms(query)
    if not terms:
        return []
    tsq = " | ".join(f"{t}:*" for t in terms)
    rows = conn.execute(
        f"SELECT {_CHUNK_COLS}, ts_rank_cd(c.tsv, q) AS rank FROM chunks c JOIN documents d ON d.id = c.document_id, "
        "to_tsquery('simple', %s) q WHERE c.tsv @@ q "
        "ORDER BY ts_rank_cd(c.tsv, q) DESC, d.created_at DESC NULLS LAST LIMIT %s",
        (tsq, k),
    ).fetchall()
    hits = []
    for r in rows:
        h = _hit(r)
        h.detail["keyword_rank"] = round(float(r["rank"]), 4)
        hits.append(h)
    if hits:
        return hits
    # Fall back to a substring match for short or unusual queries (names, partial words).
    words = [w for w in terms if len(w) > 2][:5]
    if not words:
        return []
    cond = " OR ".join(["c.text ILIKE %s"] * len(words))
    rows = conn.execute(
        f"SELECT {_CHUNK_COLS} FROM chunks c JOIN documents d ON d.id = c.document_id WHERE {cond} "
        "ORDER BY d.created_at DESC NULLS LAST LIMIT %s",
        [*(f"%{w}%" for w in words), k],
    ).fetchall()
    return [_hit(r) for r in rows]


def fuse(*ranked: tuple[str, list[Hit]]) -> list[Hit]:
    """Reciprocal rank fusion."""
    by_id: dict[str, Hit] = {}
    for label, hits in ranked:
        for rank, h in enumerate(hits):
            cur = by_id.setdefault(h.chunk_id, h)
            cur.score += 1.0 / (RRF_K + rank + 1)
            if label not in cur.via:
                cur.via.append(label)
    return sorted(by_id.values(), key=lambda h: h.score, reverse=True)


async def search(conn: psycopg.Connection, embedder: Embedder, query: str, k: int = 10,
                 trace: list[dict] | None = None) -> list[Hit]:
    query = query.strip()
    if not query:
        return []
    ranked: list[tuple[str, list[Hit]]] = []
    t0 = time.monotonic()
    try:
        qvec = (await embedder.embed([query], query=True))[0]
        ranked.append(("vector", vector_search(conn, embedder.name, qvec, k * 2)))
    except Exception as e:  # the embedding model may be down; keyword search still works
        log.warning("vector search unavailable: %s", e)
        if trace is not None:
            trace.append({"step": "Vector search", "note": f"unavailable: {e}", "hits": []})
    if trace is not None and ranked:
        trace.append({"step": "Vector search", "note": f"embedding model {embedder.name}, cosine distance (lower is closer), "
                      f"top {k * 2}", "hits": [_trace_hit(h, "vector_distance") for h in ranked[0][1]],
                      "ms": round((time.monotonic() - t0) * 1000)})
    t1 = time.monotonic()
    kw = keyword_search(conn, query, k * 2)
    ranked.append(("keyword", kw))
    if trace is not None:
        trace.append({"step": "Keyword search", "note": f"any of: {', '.join(_terms(query)) or '(no content words)'} "
                      "(prefix match, Postgres full-text rank)", "hits": [_trace_hit(h, "keyword_rank") for h in kw],
                      "ms": round((time.monotonic() - t1) * 1000)})
    fused = fuse(*ranked)[:k]
    if trace is not None:
        trace.append({"step": "Fusion", "note": f"reciprocal rank fusion (k={RRF_K}), keep top {k}",
                      "hits": [_trace_hit(h, "score") for h in fused]})
    return fused


def _trace_hit(h: Hit, key: str) -> dict:
    value = round(h.score, 4) if key == "score" else h.detail.get(key)
    return {"title": h.title, "doc_id": h.doc_id, "chunk_id": h.chunk_id, "kind": h.kind, "sensitivity": h.sensitivity,
            "attachment": h.attachment, "value": value, "via": list(h.via), "snippet": h.text[:160]}


def expand(conn: psycopg.Connection, seed_doc_ids: list[str], limit: int = 4) -> list[Hit]:
    """One hop through the graph: documents sharing people, places, organisations or topics with
    the seeds. People and other mentions count more than broad topics."""
    if not seed_doc_ids:
        return []
    seeds = [encode(iri("doc", d)) for d in seed_doc_ids]
    doc_prefix = encode(iri("doc", "x"))[:-2]  # "<urn:wakari:doc:"
    rows = conn.execute(
        """
        WITH ents AS (
          SELECT DISTINCT q.p, q.o FROM quads q
          WHERE q.s = ANY(%(seeds)s) AND q.p IN (%(mentions)s, %(subject)s)
        ), other AS (
          SELECT q.s AS doc, sum(CASE WHEN q.p = %(mentions)s THEN 2 ELSE 1 END) AS weight
          FROM quads q JOIN ents ON q.p = ents.p AND q.o_md5 = md5(ents.o)::uuid AND q.o = ents.o
          WHERE NOT (q.s = ANY(%(seeds)s)) AND left(q.s, length(%(prefix)s)) = %(prefix)s
          GROUP BY q.s
        )
        SELECT DISTINCT ON (d.id) other.weight, """ + _CHUNK_COLS + """
        FROM other
        JOIN documents d ON d.id = substr(other.doc, length(%(prefix)s) + 1, length(other.doc) - length(%(prefix)s) - 1)
        JOIN chunks c ON c.document_id = d.id
        ORDER BY d.id, c.position
        """,
        {"seeds": seeds, "mentions": encode(SCHEMA.mentions), "subject": encode(DCTERMS.subject), "prefix": doc_prefix},
    ).fetchall()
    rows = sorted(rows, key=lambda r: (r["weight"], r["created_at"].timestamp() if r["created_at"] else 0), reverse=True)
    hits = []
    for r in rows[:limit]:
        h = _hit(r)
        h.via = ["graph"]
        h.detail["graph_weight"] = int(r["weight"])
        hits.append(h)
    return hits


ANSWER_SYSTEM = """You answer questions from the user's own notes. Use only the numbered sources
provided. Cite every claim with the source number in square brackets, like [1] or [2][3]. If the
sources don't contain the answer, say so plainly. Be concise. Dates are when the note was made."""


@dataclass
class Answer:
    question: str
    text: str
    sources: list[Hit]
    model: str | None
    withheld_private: int = 0
    trace: list[dict] = field(default_factory=list)


def _context(sources: list[Hit]) -> str:
    parts = []
    for i, h in enumerate(sources, 1):
        when = h.created_at.strftime("%Y-%m-%d %H:%M") if h.created_at else "unknown date"
        where = f", attachment {h.attachment}" if h.attachment else ""
        kind = {"capture": "note", "observation": "app event", "digest": "weekly digest"}.get(h.kind, h.kind)
        parts.append(f"[{i}] {h.title or 'Untitled'} ({kind}, {when}{where})\n{h.text}")
    return "\n\n".join(parts)


async def answer(conn: psycopg.Connection, models: Models, question: str, k: int = 6) -> Answer:
    """Retrieve, route and ask. `Answer.trace` records every step, for the prompt-chain view."""
    trace: list[dict] = [{"step": "Question", "note": "used as written (no query rewriting)", "text": question}]
    seeds = await search(conn, models.embedder, question, k, trace)
    extra = expand(conn, list(dict.fromkeys(h.doc_id for h in seeds)))
    seen = {h.chunk_id for h in seeds}
    added = [h for h in extra if h.chunk_id not in seen]
    trace.append({"step": "Graph expansion", "note": "one hop from the matched notes through shared people, places, works "
                  "and topics (weight: 2 per shared mention, 1 per shared topic); first chunk of each, up to 4 notes",
                  "hits": [_trace_hit(h, "graph_weight") for h in added]})
    sources = seeds + added
    conn.commit()

    # Private notes may only go to a local model. When the best match is private, answer locally;
    # otherwise leave the private sources out and let the main model answer from the rest.
    model: ChatModel | None = models.chat
    withheld = 0
    dropped: list[Hit] = []
    if model is None:
        reason = "no chat model configured"
    elif model.local:
        reason = f"main model {model.name} is local, so private sources can be included"
    elif not any(h.sensitivity == "private" for h in sources):
        reason = f"no private sources, so the main model {model.name} answers"
    elif sources[0].sensitivity == "private" and models.local_chat is not None:
        model = models.local_chat
        reason = (f"the best match is private, so the local model {model.name} answers "
                  f"(private notes never go to {models.chat.name})")
    else:
        dropped = [h for h in sources if h.sensitivity == "private"]
        withheld = len(dropped)
        sources = [h for h in sources if h.sensitivity != "private"]
        reason = (f"{withheld} private source(s) left out because they may not go to {model.name}, "
                  "and the best match is not private")
    trace.append({"step": "Routing", "note": reason, "model": model.name if model else None,
                  "hits": [_trace_hit(h, "score") for h in dropped]})
    if model is None:
        return Answer(question, "No chat model is configured, so here are the most relevant notes.", sources, None,
                      trace=trace)
    if not sources:
        return Answer(question, "I couldn't find anything in your notes about that.", [], model.name, trace=trace)
    from .entities import owner

    me = owner(conn)
    conn.commit()
    who = f"The notes belong to {me[1]}; \"I\" and \"me\" in the notes and the question mean {me[1]}. " if me else ""
    who += "Sources from apps are the owner's own activity (things they added, read, practised or did).\n\n"
    prompt = f"{who}Sources:\n\n{_context(sources)}\n\nQuestion: {question}"
    trace.append({"step": "Prompt", "note": f"sent to {model.name}", "system": ANSWER_SYSTEM, "user": prompt})
    t0 = time.monotonic()
    if hasattr(model, "complete_with_usage"):
        text, usage = await model.complete_with_usage(ANSWER_SYSTEM, prompt, max_tokens=1500)
    else:
        text, usage = await model.complete(ANSWER_SYSTEM, prompt, max_tokens=1500), {}
    trace.append({"step": "Response", "note": f"from {usage.get('model') or model.name}", "raw": text,
                  "usage": {k: v for k, v in usage.items() if k != "model"}, "ms": round((time.monotonic() - t0) * 1000)})
    return Answer(question, text.strip(), sources, model.name, withheld, trace)
