"""Graph data for the explorer's interactive graph view (Cytoscape.js elements)."""

from __future__ import annotations

import json
from typing import Any

import psycopg
from rdflib import URIRef
from rdflib.namespace import DCTERMS, PROV, RDF, SKOS

from ..rdfstore import decode, encode
from ..vocab import PREFIXES, SCHEMA, WK, iri_parts

TYPES = ["doc", "person", "topic", "org", "place", "work", "attachment", "chunk", "other"]
LABEL_PREDICATES = [SKOS.prefLabel, SCHEMA.name, DCTERMS.title]
EDGE_LABELS = {
    str(SCHEMA.mentions): "mentions",
    str(DCTERMS.subject): "about",
    str(SCHEMA.associatedMedia): "attachment",
    str(WK.chunkOf): "chunk of",
    str(PROV.wasDerivedFrom): "derived from",
    str(SKOS.broader): "broader",
    str(SKOS.inScheme): "in scheme",
    str(WK.publishedBy): "published by",
    str(SCHEMA.author): "by",
    str(SCHEMA.about): "about",
}
# Overview edges: what connects notes to the things they're about, and who wrote them.
OVERVIEW_PREDICATES = [SCHEMA.mentions, DCTERMS.subject, SCHEMA.associatedMedia, SCHEMA.author, SCHEMA.about]
# Edges never drawn when expanding a node (bookkeeping, not knowledge).
HIDDEN_PREDICATES = {str(RDF.type), str(SKOS.inScheme), str(PROV.wasGeneratedBy)}
PAGES = {"doc": "/doc/", "topic": "/topic/", "person": "/entity/person/", "org": "/entity/org/",
         "place": "/entity/place/", "work": "/entity/work/", "attachment": "/attachment/", "chunk": "/chunk/"}


def kind_of(node: str) -> str:
    parts = iri_parts(node)
    if parts and parts[0] in TYPES:
        return parts[0]
    return "other"


def short(node: str) -> str:
    for p, ns in PREFIXES.items():
        if node.startswith(str(ns)):
            return f"{p}:{node[len(str(ns)):]}"
    return node


def edge_label(p: str) -> str:
    from ..entities import RELATION_PREDICATES

    if p in RELATION_PREDICATES:
        return RELATION_PREDICATES[p].replace("_", " ")
    return EDGE_LABELS.get(p) or short(p).split(":")[-1]


def labels(conn: psycopg.Connection, nodes: list[str]) -> dict[str, str]:
    if not nodes:
        return {}
    rows = conn.execute(
        "SELECT s, p, o FROM quads WHERE s = ANY(%s) AND p = ANY(%s)",
        ([f"<{n}>" for n in nodes], [encode(p) for p in LABEL_PREDICATES]),
    ).fetchall()
    rank = {encode(p): i for i, p in enumerate(LABEL_PREDICATES)}
    best: dict[str, tuple[int, str]] = {}
    for r in rows:
        n = r["s"][1:-1]
        cand = (rank[r["p"]], str(decode(r["o"])))
        if n not in best or cand < best[n]:
            best[n] = cand
    # attachments and chunks carry their names in SQL tables as well
    return {n: v[1] for n, v in best.items()}


def _node(n: str, label: str | None, base: str, owner: str | None = None) -> dict[str, Any]:
    kind = kind_of(n)
    parts = iri_parts(n)
    page = base + PAGES[kind] + parts[1] if parts and kind in PAGES else None
    text = label or (f"chunk {parts[1][-6:]}" if kind == "chunk" and parts else short(n))
    data = {"id": n, "label": text[:60], "full": text, "kind": kind, "page": page}
    if owner and n == owner:
        data["owner"] = True
        data["label"] = f"You · {text[:50]}"
    return {"data": data}


def _owner(conn) -> str | None:
    from ..entities import owner

    me = owner(conn)
    return str(me[0]) if me else None


def elements(conn: psycopg.Connection, triples: list[tuple[str, str, str]], base: str,
             extra_nodes: list[str] = ()) -> dict[str, Any]:
    """Turn (s, p, o) IRI triples into Cytoscape elements, with labels and types."""
    nodes: list[str] = list(dict.fromkeys([*extra_nodes, *(t[0] for t in triples), *(t[2] for t in triples)]))
    names = labels(conn, nodes)
    me = _owner(conn)
    out_nodes = [_node(n, names.get(n), base, me) for n in nodes]
    out_edges = []
    seen = set()
    for s, p, o in triples:
        key = (s, p, o)
        if key in seen:
            continue
        seen.add(key)
        out_edges.append({"data": {"id": f"{s}|{p}|{o}", "source": s, "target": o, "label": edge_label(p), "pred": p}})
    return {"nodes": out_nodes, "edges": out_edges}


def overview(conn: psycopg.Connection, base: str, limit_docs: int = 200, topic: str | None = None) -> dict[str, Any]:
    """Recent notes and everything they mention, are about, or have attached."""
    if topic:
        docs = conn.execute(
            "SELECT DISTINCT q.s FROM quads q WHERE q.p = %s AND q.o_md5 = md5(%s)::uuid AND q.o = %s",
            (encode(DCTERMS.subject), f"<{topic}>", f"<{topic}>"),
        ).fetchall()
        doc_nodes = [r["s"] for r in docs][:limit_docs]
    else:
        rows = conn.execute("SELECT id FROM documents ORDER BY created_at DESC NULLS LAST LIMIT %s", (limit_docs,)).fetchall()
        from ..vocab import iri

        doc_nodes = [encode(iri("doc", r["id"])) for r in rows]
    if not doc_nodes:
        return {"nodes": [], "edges": []}
    rows = conn.execute(
        "SELECT DISTINCT s, p, o FROM quads WHERE s = ANY(%s) AND p = ANY(%s)",
        (doc_nodes, [encode(p) for p in OVERVIEW_PREDICATES]),
    ).fetchall()
    triples = [(r["s"][1:-1], r["p"][1:-1], r["o"][1:-1]) for r in rows if r["o"].startswith("<")]
    # Relationships between the people, places and organisations on screen (spouse, lives in, …).
    from ..entities import RELATION_PREDICATES

    ents = list({t[2] for t in triples if kind_of(t[2]) in ("person", "org", "place", "work")})
    if ents:
        rel_rows = conn.execute(
            "SELECT DISTINCT s, p, o FROM quads WHERE s = ANY(%s) AND p = ANY(%s) AND left(o, 1) = '<'",
            ([f"<{e}>" for e in ents], [f"<{p}>" for p in RELATION_PREDICATES]),
        ).fetchall()
        triples += [(r["s"][1:-1], r["p"][1:-1], r["o"][1:-1]) for r in rel_rows]
    return elements(conn, triples, base, [d[1:-1] for d in doc_nodes])


def neighbours(conn: psycopg.Connection, node: str, base: str, limit: int = 150) -> dict[str, Any]:
    """Every IRI linked to or from `node`, in any graph (except bookkeeping edges)."""
    enc = f"<{node}>"
    hidden = list(HIDDEN_PREDICATES)
    out_rows = conn.execute(
        "SELECT DISTINCT s, p, o FROM quads WHERE s = %s AND left(o, 1) = '<' AND NOT (p = ANY(%s)) LIMIT %s",
        (enc, [f"<{h}>" for h in hidden], limit),
    ).fetchall()
    in_rows = conn.execute(
        "SELECT DISTINCT s, p, o FROM quads WHERE o_md5 = md5(%s)::uuid AND o = %s AND NOT (p = ANY(%s)) "
        "AND g <> %s LIMIT %s",
        (enc, enc, [f"<{h}>" for h in hidden], encode(URIRef("urn:x-rdflib:default")), limit),
    ).fetchall()
    triples = [(r["s"][1:-1], r["p"][1:-1], r["o"][1:-1]) for r in [*out_rows, *in_rows]]
    return elements(conn, triples, base, [node])


def from_sparql(conn: psycopg.Connection, result: dict[str, Any], base: str) -> dict[str, Any]:
    """Draw a SPARQL result: CONSTRUCT/DESCRIBE triples directly; SELECT rows as ?s ?p ?o when those
    variables exist, otherwise each row links its first IRI to the row's other IRIs."""
    triples: list[tuple[str, str, str]] = []
    nodes: list[str] = []
    if result.get("type") == "SELECT":
        vars_ = result["vars"]
        for row in result["rows"]:
            vals = dict(zip(vars_, row))
            if {"s", "p", "o"} <= set(vars_) and all(isinstance(vals[v], URIRef) for v in ("s", "p", "o")):
                triples.append((str(vals["s"]), str(vals["p"]), str(vals["o"])))
                continue
            iris = [(v, val) for v, val in vals.items() if isinstance(val, URIRef)]
            if not iris:
                continue
            head_var, head = iris[0]
            nodes.append(str(head))
            for v, val in iris[1:]:
                triples.append((str(head), f"urn:wakari:sparql-var:{v}", str(val)))
    else:
        for s, p, o in result.get("triples", []):
            if isinstance(s, URIRef) and isinstance(o, URIRef):
                triples.append((str(s), str(p), str(o)))
            elif isinstance(s, URIRef):
                nodes.append(str(s))
    els = elements(conn, triples, base, nodes)
    for e in els["edges"]:
        if e["data"]["pred"].startswith("urn:wakari:sparql-var:"):
            e["data"]["label"] = "?" + e["data"]["pred"].rsplit(":", 1)[1]
    return els


def dumps(els: dict[str, Any]) -> str:
    return json.dumps(els, ensure_ascii=False)
