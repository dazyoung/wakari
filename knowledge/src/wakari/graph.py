"""Writing a document's facts into the RDF graph, with provenance (knowledge-store.md §4–§5).

Graphs used:
- `urn:wakari:graph:entities`: the shared people, organisations, places and topics themselves
  (type and name). Never dropped when a document is re-processed.
- one named graph per document per run for its structural facts and chunks, and one for what the
  extractor proposed. Each has `prov:` metadata in the default graph, so re-processing a document
  drops exactly its own graphs.
- `urn:wakari:graph:user`: reserved for the user's own edits; never touched here.
"""

from __future__ import annotations

import json
from dataclasses import dataclass, field
from datetime import datetime, timezone
from typing import Iterable

import psycopg
from rdflib import Graph, Literal, URIRef
from rdflib.graph import DATASET_DEFAULT_GRAPH_ID
from rdflib.namespace import DCTERMS, PROV, RDF, SKOS, XSD

from .extract import Extraction
from .rdfstore import PostgresStore, decode, encode
from .vocab import SCHEMA, TOPIC_SCHEME, WK, iri, new_id

ENTITIES_GRAPH = URIRef("urn:wakari:graph:entities")
DEFAULT = encode(DATASET_DEFAULT_GRAPH_ID)

KIND_CLASSES = {
    "capture": [SCHEMA.CreativeWork, WK.Capture],
    "observation": [WK.Observation],
    "email": [SCHEMA.EmailMessage],
    "file": [SCHEMA.DigitalDocument],
    "calendar": [SCHEMA.Event],
    "digest": [SCHEMA.CreativeWork, WK.Digest],
}

SEED_TOPICS = ["Work", "Home", "Family", "Holidays", "Health", "Finance", "Learning", "Projects"]


@dataclass
class AttachmentFacts:
    id: str
    name: str
    mediatype: str | None
    bytes: int | None
    sha256: str | None


@dataclass
class DocFacts:
    doc_id: str
    kind: str
    title: str | None
    created_at: datetime | None
    sensitivity: str
    app_id: str | None
    chunk_ids: list[str]
    source_uri: str | None = None
    attachments: list[AttachmentFacts] = field(default_factory=list)
    chunk_attachments: list[str | None] = field(default_factory=list)


def _graph(store: PostgresStore, ident: URIRef) -> Graph:
    return Graph(store=store, identifier=ident, bind_namespaces="none")


def _dt(d: datetime) -> Literal:
    return Literal(d.astimezone(timezone.utc).isoformat().replace("+00:00", "Z"), datatype=XSD.dateTime)


def drop_document_graphs(conn: psycopg.Connection, doc_iri: URIRef) -> None:
    """Delete every named graph derived from a document, and their provenance metadata."""
    # Graphs holding the user's own corrections are kept: re-extraction must never undo them.
    rows = conn.execute(
        "SELECT s FROM quads q WHERE g = %s AND p = %s AND o = %s AND NOT EXISTS ("
        "  SELECT 1 FROM quads u WHERE u.g = %s AND u.s = q.s AND u.p = %s)",
        (DEFAULT, encode(PROV.wasDerivedFrom), encode(doc_iri), DEFAULT, encode(WK.assertedBy)),
    ).fetchall()
    graphs = [r["s"] for r in rows]
    if not graphs:
        return
    conn.execute("DELETE FROM quads WHERE g = ANY(%s)", (graphs,))
    # metadata: the graph nodes themselves and their activity blank nodes
    acts = conn.execute(
        "SELECT o FROM quads WHERE g = %s AND s = ANY(%s) AND p = %s",
        (DEFAULT, graphs, encode(PROV.wasGeneratedBy)),
    ).fetchall()
    subjects = graphs + [a["o"] for a in acts]
    conn.execute("DELETE FROM quads WHERE g = %s AND s = ANY(%s)", (DEFAULT, subjects))


def _provenance(store: PostgresStore, graph_iri: URIRef, doc_iri: URIRef, extractor: str, model: str | None) -> None:
    meta = _graph(store, DATASET_DEFAULT_GRAPH_ID)
    act = iri("activity", new_id())
    meta.add((graph_iri, PROV.wasDerivedFrom, doc_iri))
    meta.add((graph_iri, PROV.wasGeneratedBy, act))
    meta.add((act, RDF.type, PROV.Activity))
    meta.add((act, WK.extractor, Literal(extractor)))
    if model:
        meta.add((act, WK.model, Literal(model)))
    meta.add((act, PROV.endedAtTime, _dt(datetime.now(timezone.utc))))


def ensure_topic_scheme(store: PostgresStore) -> None:
    g = _graph(store, ENTITIES_GRAPH)
    if (TOPIC_SCHEME, RDF.type, SKOS.ConceptScheme) in g:
        return
    g.add((TOPIC_SCHEME, RDF.type, SKOS.ConceptScheme))
    g.add((TOPIC_SCHEME, SKOS.prefLabel, Literal("Topics")))
    for label in SEED_TOPICS:
        _new_topic(g, label, proposed=False)


def _new_topic(g: Graph, label: str, proposed: bool) -> URIRef:
    node = iri("topic", new_id())
    g.add((node, RDF.type, SKOS.Concept))
    g.add((node, SKOS.inScheme, TOPIC_SCHEME))
    g.add((node, SKOS.prefLabel, Literal(label)))
    if proposed:
        g.add((node, WK.status, Literal("proposed")))
    return node


def find_by_label(conn: psycopg.Connection, predicate: URIRef, label: str, rdf_type: URIRef) -> URIRef | None:
    """Exact, case-insensitive name match within the entities graph (resolution step 1, §5.4)."""
    row = conn.execute(
        """
        SELECT n.s FROM quads n
        JOIN quads t ON t.s = n.s AND t.g = n.g AND t.p = %s AND t.o = %s
        WHERE n.g = %s AND n.p = %s AND lower(n.o) = lower(%s)
        ORDER BY n.s LIMIT 1
        """,
        (encode(RDF.type), encode(rdf_type), encode(ENTITIES_GRAPH), encode(predicate), json.dumps(label, ensure_ascii=False)),
    ).fetchone()
    return URIRef(row["s"][1:-1]) if row else None


def topic_labels(conn: psycopg.Connection) -> list[str]:
    rows = conn.execute(
        "SELECT o FROM quads WHERE g = %s AND p = %s ORDER BY o",
        (encode(ENTITIES_GRAPH), encode(SKOS.prefLabel)),
    ).fetchall()
    labels = [str(decode(r["o"])) for r in rows]
    return [x for x in labels if x != "Topics"]


def write_structure(conn: psycopg.Connection, facts: DocFacts) -> URIRef:
    store = PostgresStore(conn)
    doc = iri("doc", facts.doc_id)
    gid = iri("graph", new_id())
    g = _graph(store, gid)
    for cls in KIND_CLASSES.get(facts.kind, [WK.Observation]):
        g.add((doc, RDF.type, cls))
    if facts.title:
        g.add((doc, DCTERMS.title, Literal(facts.title)))
    if facts.created_at:
        g.add((doc, DCTERMS.created, _dt(facts.created_at)))
    g.add((doc, WK.sensitivity, Literal(facts.sensitivity)))
    if facts.app_id:
        g.add((doc, WK.publishedBy, URIRef(f"urn:wakari:app:{facts.app_id}")))
    if facts.source_uri:
        g.add((doc, SCHEMA.url, URIRef(facts.source_uri)))
    for a in facts.attachments:
        node = iri("attachment", a.id)
        is_image = (a.mediatype or "").startswith("image/")
        g.add((node, RDF.type, SCHEMA.ImageObject if is_image else SCHEMA.MediaObject))
        g.add((node, SCHEMA.name, Literal(a.name)))
        if a.mediatype:
            g.add((node, SCHEMA.encodingFormat, Literal(a.mediatype)))
        if a.bytes is not None:
            g.add((node, SCHEMA.contentSize, Literal(a.bytes)))
        if a.sha256:
            g.add((node, SCHEMA.sha256, Literal(a.sha256)))
        g.add((doc, SCHEMA.associatedMedia, node))
    for pos, cid in enumerate(facts.chunk_ids):
        c = iri("chunk", cid)
        g.add((c, RDF.type, WK.Chunk))
        g.add((c, WK.chunkOf, doc))
        g.add((c, SCHEMA.position, Literal(pos)))
        owner = facts.chunk_attachments[pos] if pos < len(facts.chunk_attachments) else None
        if owner:
            g.add((c, PROV.wasDerivedFrom, iri("attachment", owner)))
    _provenance(store, gid, doc, "structure/1", None)
    return gid


def write_extraction(conn: psycopg.Connection, doc_id: str, ex: Extraction, topic_hints: Iterable[str] = (),
                     resolver=None, kind: str | None = None) -> URIRef | None:
    """Topics, mentions, relations from one note into a new named graph for this run."""
    from . import entities

    store = PostgresStore(conn)
    ensure_topic_scheme(store)
    ents = _graph(store, ENTITIES_GRAPH)
    doc = iri("doc", doc_id)
    gid = iri("graph", new_id())
    g = _graph(store, gid)
    wrote = False

    labels = list(dict.fromkeys([*(t for t in topic_hints if t), *ex.topics]))
    for label in labels:
        node = find_by_label(conn, SKOS.prefLabel, label, SKOS.Concept)
        if node is None:
            node = _new_topic(ents, label, proposed=True)
        g.add((doc, DCTERMS.subject, node))
        wrote = True
    if resolver is None:
        me = entities.owner(conn)
        resolver = entities.Resolver(conn, [], me[0] if me else None)
    if entities.write_entities(conn, g, doc, ex, resolver):
        wrote = True
    if kind == "capture" and resolver.owner is not None:
        g.add((doc, SCHEMA.author, resolver.owner))
        wrote = True
    if not wrote:
        return None
    _provenance(store, gid, doc, "llm-entities/2" if ex.model else "rules/1", ex.model)
    return gid
