"""An rdflib Store backed by the `quads` table in Postgres (knowledge-store.md §5.2, option 2).

Terms are stored in N-Triples-like text form:

    <urn:wakari:person:01…>        IRI
    _:b0                           blank node
    "Darren"                       plain literal (JSON string escaping)
    "Hello"@en                     language-tagged literal
    "2026-11-30"^^<…#date>         typed literal

so the hot paths can also be queried with plain SQL, e.g. `WHERE p = '<https://schema.org/mentions>'`.

The store uses the caller's psycopg connection and never commits: ingestion writes a document,
its chunks and its triples in one transaction.
"""

from __future__ import annotations

import json
import threading
from typing import Any, Iterable, Iterator

import psycopg
from rdflib import BNode, Dataset, Graph, Literal, URIRef
from rdflib.graph import DATASET_DEFAULT_GRAPH_ID
from rdflib.store import Store
from rdflib.term import Node

from .vocab import PREFIXES

_decoder = json.JSONDecoder()


def encode(term: Node) -> str:
    if isinstance(term, URIRef):
        return f"<{term}>"
    if isinstance(term, BNode):
        return f"_:{term}"
    if isinstance(term, Literal):
        lex = json.dumps(str(term), ensure_ascii=False)
        if term.language:
            return f"{lex}@{term.language}"
        if term.datatype:
            return f"{lex}^^<{term.datatype}>"
        return lex
    raise TypeError(f"cannot store term {term!r}")


def decode(text: str) -> Node:
    if text.startswith("<"):
        return URIRef(text[1:-1])
    if text.startswith("_:"):
        return BNode(text[2:])
    value, end = _decoder.raw_decode(text)
    rest = text[end:]
    if rest.startswith("@"):
        return Literal(value, lang=rest[1:])
    if rest.startswith("^^<"):
        return Literal(value, datatype=URIRef(rest[3:-1]))
    return Literal(value)


def _ctx_id(context: Any) -> str | None:
    if context is None:
        return None
    ident = getattr(context, "identifier", context)
    if str(ident) == "__UNION__":
        return None
    return encode(ident)


class PostgresStore(Store):
    context_aware = True
    formula_aware = False
    transaction_aware = False
    graph_aware = True

    def __init__(self, conn: psycopg.Connection):
        super().__init__()
        self.conn = conn
        self._ns: dict[str, URIRef] = {p: URIRef(str(ns)) for p, ns in PREFIXES.items()}

    # -- writing ------------------------------------------------------------------------------

    def add(self, triple, context, quoted: bool = False) -> None:  # type: ignore[override]
        s, p, o = triple
        g = _ctx_id(context) or encode(DATASET_DEFAULT_GRAPH_ID)
        self.conn.execute(
            "INSERT INTO quads (s, p, o, g) VALUES (%s, %s, %s, %s) ON CONFLICT DO NOTHING",
            (encode(s), encode(p), encode(o), g),
        )

    def addN(self, quads: Iterable) -> None:  # type: ignore[override]  # noqa: N802
        rows = [
            (encode(s), encode(p), encode(o), _ctx_id(c) or encode(DATASET_DEFAULT_GRAPH_ID))
            for s, p, o, c in quads
        ]
        if rows:
            with self.conn.cursor() as cur:
                cur.executemany(
                    "INSERT INTO quads (s, p, o, g) VALUES (%s, %s, %s, %s) ON CONFLICT DO NOTHING",
                    rows,
                )

    def remove(self, triple, context=None) -> None:  # type: ignore[override]
        where, params = self._where(triple, context)
        self.conn.execute(f"DELETE FROM quads {where}", params)

    def add_graph(self, graph: Graph) -> None:
        # Graphs exist while they hold triples; nothing to record for an empty one.
        return None

    def remove_graph(self, graph: Graph) -> None:
        self.conn.execute("DELETE FROM quads WHERE g = %s", (encode(graph.identifier),))

    # -- reading ------------------------------------------------------------------------------

    def _where(self, triple, context) -> tuple[str, list[Any]]:
        s, p, o = triple
        clauses: list[str] = []
        params: list[Any] = []
        if s is not None:
            clauses.append("s = %s")
            params.append(encode(s))
        if p is not None:
            clauses.append("p = %s")
            params.append(encode(p))
        if o is not None:
            enc = encode(o)
            clauses.append("o_md5 = md5(%s)::uuid AND o = %s")
            params += [enc, enc]
        g = _ctx_id(context)
        if g is not None:
            clauses.append("g = %s")
            params.append(g)
        where = ("WHERE " + " AND ".join(clauses)) if clauses else ""
        return where, params

    def _graph(self, g: str) -> Graph:
        return Graph(store=self, identifier=decode(g), bind_namespaces="none")  # type: ignore[arg-type]

    def triples(self, triple_pattern, context=None):  # type: ignore[override]
        where, params = self._where(triple_pattern, context)
        if _ctx_id(context) is not None:
            sql = f"SELECT s, p, o, ARRAY[g] AS gs FROM quads {where}"
        else:
            sql = f"SELECT s, p, o, array_agg(g) AS gs FROM quads {where} GROUP BY s, p, o"
        rows = self.conn.execute(sql, params).fetchall()
        for r in rows:
            triple = (decode(r["s"]), decode(r["p"]), decode(r["o"]))
            gs = r["gs"]
            yield triple, (self._graph(g) for g in gs)

    def __len__(self, context=None) -> int:  # type: ignore[override]
        g = _ctx_id(context)
        if g is None:
            row = self.conn.execute("SELECT count(*) AS n FROM (SELECT DISTINCT s, p, o FROM quads) t").fetchone()
        else:
            row = self.conn.execute("SELECT count(*) AS n FROM quads WHERE g = %s", (g,)).fetchone()
        return int(row["n"])  # type: ignore[index]

    def contexts(self, triple=None) -> Iterator[Graph]:  # type: ignore[override]
        if triple is None:
            rows = self.conn.execute("SELECT DISTINCT g FROM quads").fetchall()
        else:
            where, params = self._where(triple, None)
            rows = self.conn.execute(f"SELECT DISTINCT g FROM quads {where}", params).fetchall()
        for r in rows:
            yield self._graph(r["g"])

    # -- namespaces (kept in memory; they're presentation, not data) --------------------------

    def bind(self, prefix: str, namespace: URIRef, override: bool = True) -> None:  # type: ignore[override]
        if override or prefix not in self._ns:
            for k, v in list(self._ns.items()):
                if v == namespace and k != prefix:
                    del self._ns[k]
            self._ns[prefix] = URIRef(str(namespace))

    def namespace(self, prefix: str) -> URIRef | None:  # type: ignore[override]
        return self._ns.get(prefix)

    def prefix(self, namespace: URIRef) -> str | None:  # type: ignore[override]
        for k, v in self._ns.items():
            if v == namespace:
                return k
        return None

    def namespaces(self):  # type: ignore[override]
        yield from list(self._ns.items())


# rdflib parses SPARQL with pyparsing, whose parse actions are not safe to run for the first time
# from several threads at once: a race there permanently breaks the parser for the process
# ("Param.postParse2() missing 1 required positional argument"). Every query goes through this lock.
QUERY_LOCK = threading.RLock()


class LockedDataset(Dataset):
    def query(self, *args, **kwargs):  # type: ignore[override]
        with QUERY_LOCK:
            return super().query(*args, **kwargs)


def warm_up() -> None:
    """Parse a query that uses most of the grammar once, so later queries reuse a settled parser."""
    with QUERY_LOCK:
        Dataset().query(
            "SELECT ?p (COUNT(DISTINCT ?d) AS ?c) WHERE { VALUES ?z { 1 } { ?d <x:a> ?p } UNION { ?p <x:b> ?d } "
            "OPTIONAL { ?p <x:n>/<x:m>* ?n } BIND(STR(?p) AS ?s) FILTER(?p != <x:x> && !BOUND(?q)) "
            "GRAPH ?g { ?d ?pp ?oo } } GROUP BY ?p HAVING (COUNT(?d) > 0) ORDER BY DESC(?c) LIMIT 5"
        )
        Dataset().query("ASK { ?s ?p ?o }")
        Dataset().query("CONSTRUCT { ?s <x:p> ?o } WHERE { ?s ?p ?o }")


def dataset(conn: psycopg.Connection):
    """An rdflib Dataset over Postgres. Queries see the union of all named graphs."""
    return LockedDataset(store=PostgresStore(conn), default_union=True)
