"""The owner, graph-aware resolution, relations, and corrections stated in notes."""

from rdflib.namespace import OWL, RDF

from wakari import entities, events, pipeline, rdfstore
from wakari.inbox import capture_event
from wakari.vocab import SCHEMA, SPARQL_PREFIXES

N = 0


def note(text: str) -> str:
    global N
    N += 1
    return f"""---
wakari_format: 1
id: 00000000-0000-0000-0000-{N:012d}
source: dictation
started: 2026-11-30T12:{N % 60:02d}:00Z
---

# Note {N}

## Transcript

{text}
"""


async def ingest(conn, settings, models, text, extraction, name=None):
    models.extractor.extraction = {"topics": [], "people": [], "organizations": [], "places": [],
                                   "relations": [], "corrections": [], **extraction}
    f = settings.inbox_dir / (name or f"n{N}.md")
    f.write_text(text)
    pipeline.intake(conn, events.validate(capture_event(f, settings.inbox_dir, f.read_bytes())))
    assert await pipeline.run_one(conn, settings, models)
    conn.commit()
    return f


def people(conn):
    rows = conn.execute(
        "SELECT DISTINCT n.o FROM quads t JOIN quads n ON n.s = t.s AND n.p = %s AND n.g = t.g "
        "WHERE t.p = %s AND t.o = %s AND t.g = %s ORDER BY n.o",
        (rdfstore.encode(SCHEMA.name), rdfstore.encode(RDF.type), rdfstore.encode(SCHEMA.Person),
         rdfstore.encode(entities.ENTITIES_GRAPH)),
    ).fetchall()
    return [str(rdfstore.decode(r["o"])) for r in rows]


def ask(conn, q):
    return list(rdfstore.dataset(conn).query(SPARQL_PREFIXES + q))


def P(name, existing="", about=""):
    return {"name": name, "existing": existing, "about": about}


async def test_owner_relations_and_known_entities(conn, settings, models):
    settings.owner_name = "Sam Lee"
    await ingest(conn, settings, models, note("I'm married to Christina."),
                 {"people": [P("Christina", about="my wife"), P("I")],
                  "relations": [{"subject": "OWNER", "relation": "spouse", "object": "Christina"}]})
    assert people(conn) == ["Christina", "Sam Lee"]
    me, name = entities.owner(conn)
    assert name == "Sam Lee"
    rows = ask(conn, f"SELECT ?n WHERE {{ <{me}> schema:spouse ?w . ?w schema:name ?n . ?w schema:spouse <{me}> }}")
    assert [str(r.n) for r in rows] == ["Christina"]
    assert ask(conn, f"ASK {{ ?doc schema:author <{me}> }}")[0]  # dictations are by the owner
    # the extractor is told who the owner is and what's known, under short keys
    prompt = models.extractor.prompts[-1]
    assert "OWNER: Sam Lee" in prompt

    # a later note spells her differently; the extractor matches it to the known key
    known = entities.known(conn)
    key = next(k["key"] for k in known if k["name"] == "Christina")
    await ingest(conn, settings, models, note("Kristina and I went to Leeds."),
                 {"people": [P("Kristina", existing=key)], "places": [P("Leeds")]})
    assert people(conn) == ["Christina", "Sam Lee"]  # no new person
    assert "Kristina" in next(k for k in entities.known(conn) if k["name"] == "Christina")["aliases"]


async def test_same_as_merge_is_kept_and_revertible(conn, settings, models):
    settings.owner_name = None
    await ingest(conn, settings, models, note("Kristina called."), {"people": [P("Kristina")]})
    f2 = await ingest(conn, settings, models, note("Christina sent flowers."), {"people": [P("Christina")]})
    assert people(conn) == ["Christina", "Kristina"]

    corr = {"corrections": [{"action": "same_as", "entity": "Kristina", "other": "Christina", "value": ""}]}
    f3 = await ingest(conn, settings, models, note("Christina and Kristina are the same person."), corr)
    assert people(conn) == ["Kristina"]
    rows = ask(conn, "SELECT DISTINCT ?d WHERE { ?d schema:mentions ?p . ?p schema:name 'Kristina' }")
    assert len(rows) == 2  # both earlier notes now point at one person
    same_as = conn.execute("SELECT count(*) n FROM quads WHERE p = %s", (rdfstore.encode(OWL.sameAs),)).fetchone()["n"]
    assert same_as == 1

    # re-processing every note neither undoes nor repeats the correction
    pipeline.requeue_all(conn)
    while await pipeline.run_one(conn, settings, models):
        pass
    conn.commit()
    assert people(conn) == ["Kristina"]
    assert conn.execute("SELECT count(*) n FROM corrections WHERE reverted_at IS NULL").fetchone()["n"] == 1

    # and a note can undo it
    await ingest(conn, settings, models, note("Actually Christina is not Kristina."),
                 {"corrections": [{"action": "not_same", "entity": "Kristina", "other": "Christina", "value": ""}]})
    assert people(conn) == ["Christina", "Kristina"]


async def test_owner_by_voice_rename_retype_and_retract(conn, settings, models):
    settings.owner_name = None
    await ingest(conn, settings, models, note("My name is Sam Lee and I work for Acme."),
                 {"organizations": [P("Acme")],
                  "relations": [{"subject": "OWNER", "relation": "works_for", "object": "Acme"}],
                  "corrections": [{"action": "owner_is", "entity": "OWNER", "other": "", "value": "Sam Lee"}]})
    me, name = entities.owner(conn)
    assert name == "Sam Lee"
    # the relation in the same note was written before the owner existed; re-processing links it
    f = settings.inbox_dir / f"n{N}.md"
    pipeline.intake(conn, events.validate(capture_event(f, settings.inbox_dir, f.read_bytes(), updated=True) | {"id": "again"}))
    assert await pipeline.run_one(conn, settings, models)
    conn.commit()
    assert ask(conn, f"ASK {{ <{me}> schema:worksFor ?o . ?o schema:name 'Acme' }}")[0]

    await ingest(conn, settings, models, note("I left Acme last month. Also, call me Samuel Lee."),
                 {"corrections": [{"action": "retract_relation", "entity": "OWNER", "other": "Acme", "value": "works_for"},
                                  {"action": "owner_is", "entity": "OWNER", "other": "", "value": "Samuel Lee"},
                                  {"action": "retype", "entity": "Acme", "other": "", "value": "place"}]})
    assert entities.owner(conn)[1] == "Samuel Lee"
    assert not ask(conn, f"ASK {{ <{me}> schema:worksFor ?o }}")[0]
    assert ask(conn, "ASK { ?o a schema:Place ; schema:name 'Acme' }")[0]
    # re-extracting the first note doesn't bring the retracted relation back
    pipeline.requeue_all(conn)
    while await pipeline.run_one(conn, settings, models):
        pass
    conn.commit()
    assert not ask(conn, f"ASK {{ <{me}> schema:worksFor ?o }}")[0]
    assert entities.owner(conn)[1] == "Samuel Lee"

    # every correction can be reverted
    rid = conn.execute("SELECT id FROM corrections WHERE action = 'rename' OR (action = 'owner_is' AND summary LIKE 'renamed%%') "
                       "ORDER BY applied_at DESC LIMIT 1").fetchone()["id"]
    assert entities.revert(conn, rid)
    conn.commit()
    assert entities.owner(conn)[1] == "Sam Lee"


async def test_gc_removes_orphans(conn, settings, models):
    settings.owner_name = "Sam Lee"
    f = await ingest(conn, settings, models, note("Met Priya."), {"people": [P("Priya")]})
    assert "Priya" in people(conn)
    # the note is edited and no longer mentions Priya
    models.extractor.extraction = {"people": [], "relations": [], "corrections": [], "topics": []}
    f.write_text(f.read_text().replace("Met Priya.", "Met nobody."))
    pipeline.intake(conn, events.validate(capture_event(f, settings.inbox_dir, f.read_bytes(), updated=True)))
    assert await pipeline.run_one(conn, settings, models)
    conn.commit()
    assert people(conn) == ["Sam Lee"]  # the owner is kept even with no mentions
