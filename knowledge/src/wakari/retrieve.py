"""Retrieval: hybrid search, graph expansion and cited answers (knowledge-store.md §7)."""

from __future__ import annotations

import logging
import re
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
        "SELECT {cols} FROM chunk_embeddings e JOIN chunks c ON c.id = e.chunk_id "
        "JOIN documents d ON d.id = c.document_id WHERE e.model = {model} "
        "ORDER BY e.embedding::vector({dim}) <=> %s::vector({dim}) LIMIT %s"
    ).format(cols=sql.SQL(_CHUNK_COLS), model=sql.Literal(model), dim=sql.Literal(dim))
    return [_hit(r) for r in conn.execute(q, (_vec(qvec), k)).fetchall()]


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
        f"SELECT {_CHUNK_COLS} FROM chunks c JOIN documents d ON d.id = c.document_id, "
        "to_tsquery('simple', %s) q WHERE c.tsv @@ q "
        "ORDER BY ts_rank_cd(c.tsv, q) DESC, d.created_at DESC NULLS LAST LIMIT %s",
        (tsq, k),
    ).fetchall()
    hits = [_hit(r) for r in rows]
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


async def search(conn: psycopg.Connection, embedder: Embedder, query: str, k: int = 10) -> list[Hit]:
    query = query.strip()
    if not query:
        return []
    ranked: list[tuple[str, list[Hit]]] = []
    try:
        qvec = (await embedder.embed([query], query=True))[0]
        ranked.append(("vector", vector_search(conn, embedder.name, qvec, k * 2)))
    except Exception as e:  # the embedding model may be down; keyword search still works
        log.warning("vector search unavailable: %s", e)
    ranked.append(("keyword", keyword_search(conn, query, k * 2)))
    return fuse(*ranked)[:k]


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


def _context(sources: list[Hit]) -> str:
    parts = []
    for i, h in enumerate(sources, 1):
        when = h.created_at.strftime("%Y-%m-%d %H:%M") if h.created_at else "unknown date"
        where = f", attachment {h.attachment}" if h.attachment else ""
        kind = {"capture": "note", "observation": "app event", "digest": "weekly digest"}.get(h.kind, h.kind)
        parts.append(f"[{i}] {h.title or 'Untitled'} ({kind}, {when}{where})\n{h.text}")
    return "\n\n".join(parts)


async def answer(conn: psycopg.Connection, models: Models, question: str, k: int = 6) -> Answer:
    seeds = await search(conn, models.embedder, question, k)
    extra = expand(conn, list(dict.fromkeys(h.doc_id for h in seeds)))
    seen = {h.chunk_id for h in seeds}
    sources = seeds + [h for h in extra if h.chunk_id not in seen]
    conn.commit()

    # Private notes may only go to a local model. When the best match is private, answer locally;
    # otherwise leave the private sources out and let the main model answer from the rest.
    model: ChatModel | None = models.chat
    withheld = 0
    if model is not None and not model.local and any(h.sensitivity == "private" for h in sources):
        if sources[0].sensitivity == "private" and models.local_chat is not None:
            model = models.local_chat
        else:
            withheld = sum(1 for h in sources if h.sensitivity == "private")
            sources = [h for h in sources if h.sensitivity != "private"]
    if model is None:
        return Answer(question, "No chat model is configured, so here are the most relevant notes.", sources, None)
    if not sources:
        return Answer(question, "I couldn't find anything in your notes about that.", [], model.name)
    from .entities import owner

    me = owner(conn)
    conn.commit()
    who = f"The notes belong to {me[1]}; \"I\" and \"me\" in the notes and the question mean {me[1]}. " if me else ""
    who += "Sources from apps are the owner's own activity (things they added, read, practised or did).\n\n"
    prompt = f"{who}Sources:\n\n{_context(sources)}\n\nQuestion: {question}"
    text = await model.complete(ANSWER_SYSTEM, prompt, max_tokens=1500)
    return Answer(question, text.strip(), sources, model.name, withheld)
