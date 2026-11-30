"""Namespaces and identifiers (knowledge-store.md §3 and §4)."""

from __future__ import annotations

from rdflib import Namespace, URIRef
from rdflib.namespace import DCTERMS, FOAF, OWL, PROV, RDF, RDFS, SKOS, XSD
from ulid import ULID

SCHEMA = Namespace("https://schema.org/")
WK = Namespace("urn:wakari:vocab:")

PREFIXES: dict[str, Namespace] = {
    "schema": SCHEMA,
    "foaf": Namespace(str(FOAF)),
    "skos": Namespace(str(SKOS)),
    "dcterms": Namespace(str(DCTERMS)),
    "prov": Namespace(str(PROV)),
    "owl": Namespace(str(OWL)),
    "rdf": Namespace(str(RDF)),
    "rdfs": Namespace(str(RDFS)),
    "xsd": Namespace(str(XSD)),
    "wk": WK,
}

SPARQL_PREFIXES = "\n".join(f"PREFIX {p}: <{ns}>" for p, ns in PREFIXES.items())

_base = "urn:wakari:"


def set_iri_base(base: str) -> None:
    global _base
    _base = base if base.endswith((":", "/")) else base + "/"


def new_id() -> str:
    return str(ULID())


def iri(kind: str, ident: str) -> URIRef:
    sep = ":" if _base.endswith(":") else "/"
    return URIRef(f"{_base}{kind}{sep}{ident}")


def iri_parts(node: str) -> tuple[str, str] | None:
    """Split a Wakari IRI back into (kind, id), or None if it isn't one."""
    s = str(node)
    if not s.startswith(_base):
        return None
    rest = s[len(_base):]
    sep = ":" if _base.endswith(":") else "/"
    kind, _, ident = rest.partition(sep)
    return (kind, ident) if ident else None


TOPIC_SCHEME = WK.Topics
USER_GRAPH = URIRef("urn:wakari:graph:user")
