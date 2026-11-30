"""People, organisations and places: the owner, resolution, relations, and corrections by note.

Corrections are how the graph is reshaped without a merge button: a note that says "Christina and
Kristina are the same person" or "my name is Sam Lee" is extracted as a correction and applied here.
Each applied correction is:

- a user assertion: its triples live in their own named graph with `wk:assertedBy wk:User` and
  `prov:wasDerivedFrom` the note, and that graph is never dropped when the note is re-processed;
- recorded in the `corrections` table with exactly what it removed and added, so it can be reverted
  (by a later note saying "they're not the same person", or with `wakari corrections revert`);
- idempotent: re-processing the same note does not apply it twice, and a reverted correction is not
  re-applied by re-extraction.
"""

from __future__ import annotations

import json
import logging
from typing import Any

import psycopg
from psycopg.types.json import Jsonb
from rdflib import Literal, URIRef
from rdflib.graph import DATASET_DEFAULT_GRAPH_ID
from rdflib.namespace import FOAF, OWL, PROV, RDF, XSD

from .extract import OWNER, RELATIONS, Correction, Entity, Extraction
from .rdfstore import decode, encode
from .vocab import PREFIXES, SCHEMA, WK, iri, new_id

ENTITIES_GRAPH = URIRef("urn:wakari:graph:entities")
USER_GRAPH = URIRef("urn:wakari:graph:user")
DEFAULT = encode(DATASET_DEFAULT_GRAPH_ID)

KINDS = {
    "person": ("person", [SCHEMA.Person, FOAF.Person]),
    "organization": ("org", [SCHEMA.Organization]),
    "place": ("place", [SCHEMA.Place]),
    "work": ("work", [SCHEMA.CreativeWork]),
}
TYPE_NAMES = {str(SCHEMA.Person): "person", str(SCHEMA.Organization): "organization", str(SCHEMA.Place): "place",
              str(SCHEMA.CreativeWork): "work"}
KEY_PREFIX = {"person": "P", "organization": "O", "place": "L", "work": "W"}


def predicate(rel: str) -> URIRef:
    prefix, local = RELATIONS[rel][0].split(":")
    return URIRef(str(PREFIXES[prefix]) + local)


RELATION_PREDICATES = {str(predicate(r)): r for r in RELATIONS}


def _q(conn, sql, params=()):
    return conn.execute(sql, params).fetchall()


def _add(conn, s, p, o, g) -> bool:
    row = conn.execute(
        "INSERT INTO quads (s, p, o, g) VALUES (%s, %s, %s, %s) ON CONFLICT DO NOTHING RETURNING s",
        (encode(s), encode(p), encode(o), encode(g)),
    ).fetchone()
    return row is not None


# -- owner --------------------------------------------------------------------------------------


def owner(conn: psycopg.Connection) -> tuple[URIRef, str] | None:
    row = conn.execute(
        "SELECT s FROM quads WHERE g = %s AND p = %s ORDER BY s LIMIT 1",
        (encode(USER_GRAPH), encode(WK.isOwner)),
    ).fetchone()
    if not row:
        return None
    node = URIRef(row["s"][1:-1])
    return node, name_of(conn, node) or "the owner"


def name_of(conn: psycopg.Connection, node: URIRef) -> str | None:
    row = conn.execute(
        "SELECT o FROM quads WHERE s = %s AND p = %s AND g = %s LIMIT 1",
        (encode(node), encode(SCHEMA.name), encode(ENTITIES_GRAPH)),
    ).fetchone()
    return str(decode(row["o"])) if row else None


def ensure_owner(conn: psycopg.Connection, name: str | None) -> URIRef | None:
    """Make sure an owner node exists. `name` (from local config) seeds it the first time only; after
    that the owner's name changes by note ("my name is …"), not by config."""
    current = owner(conn)
    if current:
        return current[0]
    if not name:
        return None
    node = find(conn, name, "person") or _new_entity(conn, name, "person")
    _add(conn, node, WK.isOwner, Literal(True), USER_GRAPH)
    return node


# -- lookup and resolution ----------------------------------------------------------------------


def find(conn: psycopg.Connection, name: str, kind: str | None = None) -> URIRef | None:
    """Exact, case-insensitive match on a name or alias, among known entities of `kind`."""
    types = [encode(KINDS[kind][1][0])] if kind else [encode(KINDS[k][1][0]) for k in KINDS]
    lit = json.dumps(name, ensure_ascii=False)
    row = conn.execute(
        """
        SELECT n.s FROM quads n
        JOIN quads t ON t.s = n.s AND t.g = %(ents)s AND t.p = %(type)s AND t.o = ANY(%(types)s)
        WHERE ((n.g = %(ents)s AND n.p = %(name)s) OR n.p = %(alias)s) AND lower(n.o) = lower(%(lit)s)
        ORDER BY (n.p = %(name)s) DESC, n.s LIMIT 1
        """,
        {"ents": encode(ENTITIES_GRAPH), "type": encode(RDF.type), "types": types, "name": encode(SCHEMA.name),
         "alias": encode(SCHEMA.alternateName), "lit": lit},
    ).fetchone()
    return URIRef(row["s"][1:-1]) if row else None


def _new_entity(conn, name: str, kind: str) -> URIRef:
    prefix, types = KINDS[kind]
    node = iri(prefix, new_id())
    for t in types:
        _add(conn, node, RDF.type, t, ENTITIES_GRAPH)
    _add(conn, node, SCHEMA.name, Literal(name), ENTITIES_GRAPH)
    return node


def kind_of(conn, node: URIRef) -> str | None:
    rows = _q(conn, "SELECT o FROM quads WHERE s = %s AND p = %s AND g = %s",
              (encode(node), encode(RDF.type), encode(ENTITIES_GRAPH)))
    for r in rows:
        k = TYPE_NAMES.get(r["o"][1:-1])
        if k:
            return k
    return None


def known(conn: psycopg.Connection, limit: int = 150) -> list[dict[str, Any]]:
    """The entities shown to the extractor, most mentioned first, each with a short key."""
    rows = _q(conn, """
        SELECT t.s, t.o AS type,
               (SELECT n.o FROM quads n WHERE n.s = t.s AND n.p = %(name)s AND n.g = %(ents)s LIMIT 1) AS name,
               (SELECT array_agg(DISTINCT a.o) FROM quads a WHERE a.s = t.s AND a.p = %(alias)s) AS aliases,
               (SELECT d.o FROM quads d WHERE d.s = t.s AND d.p = %(desc)s ORDER BY d.g DESC LIMIT 1) AS about,
               (SELECT count(*) FROM quads m WHERE m.o_md5 = md5(t.s)::uuid AND m.o = t.s) AS refs
        FROM quads t
        WHERE t.g = %(ents)s AND t.p = %(type)s AND t.o = ANY(%(types)s)
        ORDER BY refs DESC, t.s LIMIT %(limit)s
        """, {"name": encode(SCHEMA.name), "ents": encode(ENTITIES_GRAPH), "alias": encode(SCHEMA.alternateName),
              "desc": encode(SCHEMA.description), "type": encode(RDF.type),
              "types": [encode(KINDS[k][1][0]) for k in KINDS], "limit": limit})
    me = owner(conn)
    out = []
    counters = {k: 0 for k in KINDS}
    for r in rows:
        if not r["name"] or (me and URIRef(r["s"][1:-1]) == me[0]):
            continue
        kind = TYPE_NAMES[r["type"][1:-1]]
        counters[kind] += 1
        out.append({
            "key": f"{KEY_PREFIX[kind]}{counters[kind]}",
            "iri": URIRef(r["s"][1:-1]),
            "type": kind,
            "name": str(decode(r["name"])),
            "aliases": sorted(str(decode(a)) for a in (r["aliases"] or [])),
            "about": str(decode(r["about"]))[:120] if r["about"] else "",
        })
    return out


class Resolver:
    """Turns names, keys and OWNER from one extraction into nodes, creating new ones as needed."""

    def __init__(self, conn, known_list: list[dict[str, Any]], owner_node: URIRef | None):
        self.conn = conn
        self.by_key = {k["key"]: k for k in known_list}
        self.owner = owner_node
        self.by_name: dict[str, URIRef] = {}
        self.new_aliases: list[tuple[URIRef, str]] = []

    def entity(self, e: Entity, kind: str) -> URIRef:
        k = self.by_key.get(e.existing)
        if k and k["type"] == kind:
            node = k["iri"]
            if e.name.casefold() != k["name"].casefold() and e.name.casefold() not in {a.casefold() for a in k["aliases"]}:
                # A new spelling for a known entity becomes an alias of it (from this note).
                self.by_name[e.name.casefold()] = node
                self.new_aliases.append((node, e.name))
        else:
            node = find(self.conn, e.name, kind) or _new_entity(self.conn, e.name, kind)
        self.by_name[e.name.casefold()] = node
        return node

    def ref(self, text: str) -> URIRef | None:
        """OWNER, a key, or a name used in this note or already known."""
        if not text:
            return None
        if text.upper() == OWNER or text.casefold() in {"i", "me", "myself", "the owner", "owner"}:
            return self.owner
        if text in self.by_key:
            return self.by_key[text]["iri"]
        if text.casefold() in self.by_name:
            return self.by_name[text.casefold()]
        return find(self.conn, text)


def write_entities(conn, store_graph, doc: URIRef, ex: Extraction, resolver: Resolver) -> bool:
    """Mentions, descriptions, aliases and relations from one note, into that note's graph."""
    resolver.new_aliases = []
    g = store_graph
    wrote = False
    for kind, items in (("person", ex.people), ("organization", ex.organizations), ("place", ex.places),
                        ("work", ex.works)):
        for e in items:
            if kind == "person" and resolver.owner is not None and e.existing == OWNER:
                continue
            node = resolver.entity(e, kind)
            if node == resolver.owner:
                continue
            g.add((doc, SCHEMA.mentions, node))
            if e.about:
                g.add((node, SCHEMA.description, Literal(e.about)))
            wrote = True
    for node, alias in resolver.new_aliases:
        g.add((node, SCHEMA.alternateName, Literal(alias)))
    retracted = retracted_relations(conn)
    for r in ex.relations:
        s, o = resolver.ref(r.subject), resolver.ref(r.object)
        if s is None or o is None or s == o:
            continue
        p = predicate(r.relation)
        if (str(s), str(p), str(o)) in retracted or (RELATIONS[r.relation][1] and (str(o), str(p), str(s)) in retracted):
            continue
        g.add((s, p, o))
        if RELATIONS[r.relation][1]:
            g.add((o, p, s))
        wrote = True
    if resolver.owner is not None and ex.relations and any(resolver.ref(x) == resolver.owner for r in ex.relations for x in (r.subject, r.object)):
        g.add((doc, SCHEMA.about, resolver.owner))
    return wrote


def retracted_relations(conn) -> set[tuple[str, str, str]]:
    rows = _q(conn, "SELECT args FROM corrections WHERE action = 'retract_relation' AND reverted_at IS NULL")
    out = set()
    for r in rows:
        a = r["args"]
        if a.get("s") and a.get("p") and a.get("o"):
            out.add((a["s"], a["p"], a["o"]))
    return out


# -- corrections --------------------------------------------------------------------------------


class Skip(Exception):
    pass


def _correction_graph(conn, doc: URIRef | None, action: str) -> URIRef:
    gid = iri("graph", new_id())
    meta = DATASET_DEFAULT_GRAPH_ID
    act = iri("activity", new_id())
    if doc is not None:
        _add(conn, gid, PROV.wasDerivedFrom, doc, meta)
    _add(conn, gid, WK.assertedBy, WK.User, meta)
    _add(conn, gid, PROV.wasGeneratedBy, act, meta)
    _add(conn, act, RDF.type, PROV.Activity, meta)
    _add(conn, act, WK.extractor, Literal(f"user-correction/{action}"), meta)
    from datetime import datetime, timezone

    _add(conn, act, PROV.endedAtTime, Literal(datetime.now(timezone.utc).isoformat().replace("+00:00", "Z"), datatype=XSD.dateTime), meta)
    return gid


def _rows(conn, sql, params) -> list[list[str]]:
    return [[r["s"], r["p"], r["o"], r["g"]] for r in conn.execute(sql, params).fetchall()]


def _delete(conn, rows: list[list[str]]) -> None:
    for s, p, o, g in rows:
        conn.execute("DELETE FROM quads WHERE s=%s AND p=%s AND o_md5=md5(%s)::uuid AND o=%s AND g=%s", (s, p, o, o, g))


def _insert(conn, rows: list[list[str]]) -> list[list[str]]:
    added = []
    for s, p, o, g in rows:
        r = conn.execute("INSERT INTO quads (s, p, o, g) VALUES (%s,%s,%s,%s) ON CONFLICT DO NOTHING RETURNING s",
                         (s, p, o, g)).fetchone()
        if r:
            added.append([s, p, o, g])
    return added


def _record(conn, doc_id: str | None, action: str, args: dict, key: str, graph: URIRef | None,
            removed: list, added: list, summary: str) -> str:
    cid = new_id()
    conn.execute(
        "INSERT INTO corrections (id, document_id, action, args, dedupe_key, graph, removed, added, summary) "
        "VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s)",
        (cid, doc_id, action, Jsonb(args), key, str(graph) if graph else None, Jsonb(removed), Jsonb(added), summary),
    )
    return cid


def merge(conn, winner: URIRef, loser: URIRef, doc: URIRef | None, doc_id: str | None, key: str) -> str:
    """Rewrite every triple about or pointing at `loser` onto `winner`; keep the loser's name as an
    alias and record `loser owl:sameAs winner` (knowledge-store.md §5.4)."""
    lw, ww = encode(loser), encode(winner)
    old = _rows(conn, "SELECT s, p, o, g FROM quads WHERE s = %s OR (o_md5 = md5(%s)::uuid AND o = %s)", (lw, lw, lw))
    loser_name = name_of(conn, loser)
    # The owner flag stays with whichever node is the owner.
    moved = []
    for s, p, o, g in old:
        if p == encode(SCHEMA.name) and g == encode(ENTITIES_GRAPH):
            continue  # the loser's name becomes an alias instead
        moved.append([ww if s == lw else s, p, ww if o == lw else o, g])
    _delete(conn, old)
    added = _insert(conn, moved)
    gid = _correction_graph(conn, doc, "same_as")
    for t in ([[lw, encode(OWL.sameAs), ww, encode(gid)]] +
              ([[ww, encode(SCHEMA.alternateName), encode(Literal(loser_name)), encode(gid)]] if loser_name else [])):
        added += _insert(conn, [t])
    summary = f"merged {loser_name or loser} into {name_of(conn, winner) or winner}"
    return _record(conn, doc_id, "same_as", {"winner": str(winner), "loser": str(loser), "loser_name": loser_name},
                   key, gid, old, added, summary)


def revert(conn, correction_id: str) -> bool:
    row = conn.execute("SELECT * FROM corrections WHERE id = %s AND reverted_at IS NULL FOR UPDATE",
                       (correction_id,)).fetchone()
    if not row:
        return False
    _delete(conn, row["added"])
    _insert(conn, row["removed"])
    if row["graph"]:
        conn.execute("DELETE FROM quads WHERE g = %s", (encode(URIRef(row["graph"])),))
        conn.execute("DELETE FROM quads WHERE g = %s AND s = %s", (DEFAULT, encode(URIRef(row["graph"]))))
    conn.execute("UPDATE corrections SET reverted_at = now() WHERE id = %s", (correction_id,))
    return True


def apply_corrections(conn, doc: URIRef, doc_id: str, ex: Extraction, resolver: Resolver) -> list[str]:
    """Apply the corrections a note states. Returns human-readable summaries of what changed."""
    done = []
    for c in ex.corrections:
        try:
            s = _apply(conn, doc, doc_id, c, resolver)
        except Skip:
            continue
        if s:
            done.append(s)
    return done


def _key(doc_id: str, c: Correction) -> str:
    return "|".join([doc_id, c.action, c.entity.casefold(), c.other.casefold(), c.value.casefold()])


def _apply(conn, doc: URIRef, doc_id: str, c: Correction, r: Resolver) -> str | None:
    key = _key(doc_id, c)
    if conn.execute("SELECT 1 FROM corrections WHERE dedupe_key = %s", (key,)).fetchone():
        raise Skip  # already applied (or deliberately reverted) for this note
    if c.action == "owner_is":
        name = c.value or c.entity
        if not name or name.upper() == OWNER:
            raise Skip
        current = owner(conn)
        same = find(conn, name, "person")
        if current is None:
            node = same or _new_entity(conn, name, "person")
            gid = _correction_graph(conn, doc, "owner_is")
            added = _insert(conn, [[encode(node), encode(WK.isOwner), encode(Literal(True)), encode(USER_GRAPH)]])
            r.owner = node
            return _summary(conn, _record(conn, doc_id, "owner_is", {"owner": str(node)}, key, gid, [], added,
                                          f"set the owner to {name}"))
        node, old_name = current
        if same is not None and same != node:
            merge(conn, node, same, doc, doc_id, key + "|merge")
        if old_name.casefold() == name.casefold():
            raise Skip
        return _rename(conn, node, name, doc, doc_id, key, "owner_is")
    a = r.ref(c.entity)
    if c.action in ("same_as", "not_same"):
        b = r.ref(c.other)
        if c.action == "not_same":
            # After a merge both names resolve to the same node, so find the merge by the loser's name.
            row = conn.execute(
                "SELECT id FROM corrections WHERE action = 'same_as' AND reverted_at IS NULL AND ("
                " (args->>'winner' = ANY(%s) AND lower(args->>'loser_name') IN (lower(%s), lower(%s)))"
                " OR (args->>'winner' = %s AND args->>'loser' = %s) OR (args->>'winner' = %s AND args->>'loser' = %s))"
                " ORDER BY applied_at DESC LIMIT 1",
                ([str(x) for x in (a, b) if x is not None], c.entity, c.other, str(a), str(b), str(b), str(a)),
            ).fetchone()
            if not row:
                raise Skip
            revert(conn, row["id"])
            _record(conn, doc_id, "not_same", {"a": str(a), "b": str(b), "reverted": row["id"]}, key, None, [], [],
                    f"split {c.entity} and {c.other} again")
            return f"split {c.entity} and {c.other} again"
        if a is None or b is None or a == b:
            raise Skip
        winner, loser = (a, b) if a != r.owner and b != r.owner else ((r.owner, b if a == r.owner else a))
        cid = merge(conn, winner, loser, doc, doc_id, key)
        return _summary(conn, cid)
    if a is None:
        raise Skip
    if c.action == "rename" and c.value:
        return _rename(conn, a, c.value, doc, doc_id, key, "rename")
    if c.action == "alias" and c.value:
        gid = _correction_graph(conn, doc, "alias")
        added = _insert(conn, [[encode(a), encode(SCHEMA.alternateName), encode(Literal(c.value)), encode(gid)]])
        return _summary(conn, _record(conn, doc_id, "alias", {"node": str(a), "alias": c.value}, key, gid, [], added,
                                      f"{c.value} is another name for {name_of(conn, a)}"))
    if c.action == "retype" and c.value.casefold() in KINDS:
        kind = c.value.casefold()
        old = _rows(conn, "SELECT s, p, o, g FROM quads WHERE s = %s AND p = %s AND g = %s",
                    (encode(a), encode(RDF.type), encode(ENTITIES_GRAPH)))
        _delete(conn, old)
        added = _insert(conn, [[encode(a), encode(RDF.type), encode(t), encode(ENTITIES_GRAPH)] for t in KINDS[kind][1]])
        gid = _correction_graph(conn, doc, "retype")
        return _summary(conn, _record(conn, doc_id, "retype", {"node": str(a), "kind": kind}, key, gid, old, added,
                                      f"{name_of(conn, a)} is a {kind}"))
    if c.action == "retract_relation":
        b = r.ref(c.other)
        rel = c.value.casefold().replace(" ", "_")
        preds = [encode(predicate(rel))] if rel in RELATIONS else [encode(URIRef(p)) for p in RELATION_PREDICATES]
        if b is None:
            raise Skip
        old = _rows(conn, "SELECT s, p, o, g FROM quads WHERE p = ANY(%s) AND ((s = %s AND o = %s) OR (s = %s AND o = %s))",
                    (preds, encode(a), encode(b), encode(b), encode(a)))
        if not old and rel not in RELATIONS:
            raise Skip
        _delete(conn, old)
        p = str(predicate(rel)) if rel in RELATIONS else (old[0][1][1:-1] if old else "")
        gid = _correction_graph(conn, doc, "retract_relation")
        return _summary(conn, _record(conn, doc_id, "retract_relation", {"s": str(a), "p": p, "o": str(b)}, key, gid,
                                      old, [], f"removed {rel or 'relation'} between {name_of(conn, a)} and {name_of(conn, b)}"))
    raise Skip


def _rename(conn, node: URIRef, name: str, doc, doc_id, key, action) -> str:
    old = _rows(conn, "SELECT s, p, o, g FROM quads WHERE s = %s AND p = %s AND g = %s",
                (encode(node), encode(SCHEMA.name), encode(ENTITIES_GRAPH)))
    old_name = str(decode(old[0][2])) if old else None
    _delete(conn, old)
    added = _insert(conn, [[encode(node), encode(SCHEMA.name), encode(Literal(name)), encode(ENTITIES_GRAPH)]])
    gid = _correction_graph(conn, doc, action)
    if old_name:
        added += _insert(conn, [[encode(node), encode(SCHEMA.alternateName), encode(Literal(old_name)), encode(gid)]])
    return _summary(conn, _record(conn, doc_id, action, {"node": str(node), "name": name, "old": old_name}, key, gid,
                                  old, added, f"renamed {old_name} to {name}"))


def _summary(conn, cid: str) -> str:
    return conn.execute("SELECT summary FROM corrections WHERE id = %s", (cid,)).fetchone()["summary"]


def gc(conn) -> int:
    """Remove people, organisations and places nothing refers to any more (no mentions, relations or
    corrections), e.g. left behind when a note is re-extracted. The owner is always kept."""
    rows = _q(conn, """
        SELECT t.s FROM quads t
        WHERE t.g = %(ents)s AND t.p = %(type)s AND t.o = ANY(%(types)s)
          AND NOT EXISTS (SELECT 1 FROM quads r WHERE r.o_md5 = md5(t.s)::uuid AND r.o = t.s AND r.g <> %(ents)s)
          AND NOT EXISTS (SELECT 1 FROM quads u WHERE u.s = t.s AND u.g = %(user)s)
          AND NOT EXISTS (SELECT 1 FROM corrections c WHERE c.reverted_at IS NULL AND c.args::text LIKE '%%' || substr(t.s, 2, length(t.s) - 2) || '%%')
        """, {"ents": encode(ENTITIES_GRAPH), "type": encode(RDF.type), "user": encode(USER_GRAPH),
              "types": [encode(KINDS[k][1][0]) for k in KINDS]})
    nodes = list({r["s"] for r in rows})
    if nodes:
        conn.execute("DELETE FROM quads WHERE s = ANY(%s)", (nodes,))
    return len(nodes)
