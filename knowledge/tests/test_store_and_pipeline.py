import json

import pytest
from rdflib import Literal, URIRef
from rdflib.namespace import DCTERMS, RDF, SKOS

from wakari import events, pipeline, rdfstore, retrieve
from wakari.inbox import capture_event, watch_once
from wakari.vocab import SCHEMA, SPARQL_PREFIXES, iri

from conftest import FakeChat


def test_rdf_store_named_graphs_and_sparql(conn):
    ds = rdfstore.dataset(conn)
    p, d = iri("person", "p1"), iri("doc", "d1")
    g1 = ds.graph(URIRef("urn:wakari:graph:a"))
    g1.add((p, RDF.type, SCHEMA.Person))
    g1.add((p, SCHEMA.name, Literal("Ann")))
    g1.add((d, SCHEMA.mentions, p))
    ds.graph(URIRef("urn:wakari:graph:b")).add((d, SCHEMA.mentions, p))
    assert len(ds) == 3  # union, de-duplicated
    assert len(g1) == 3
    rows = list(ds.query(SPARQL_PREFIXES + "SELECT ?n WHERE { ?d schema:mentions ?p . ?p schema:name ?n }"))
    assert [str(r.n) for r in rows] == ["Ann"]
    graphs = {str(r.g) for r in ds.query("SELECT DISTINCT ?g WHERE { GRAPH ?g { ?s ?p ?o } }")}
    assert graphs == {"urn:wakari:graph:a", "urn:wakari:graph:b"}
    ds.remove_graph(ds.graph(URIRef("urn:wakari:graph:a")))
    assert len(ds) == 1
    g1.add((p, SCHEMA.name, Literal("Ann")))
    g1.remove((p, None, None))
    assert len(g1) == 0
    conn.rollback()


async def _ingest(conn, settings, models, text, name="2026-11-30-121827-dictation-pricing-idea.md"):
    f = settings.inbox_dir / name
    f.write_text(text)
    ev = events.validate(capture_event(f, settings.inbox_dir, f.read_bytes()))
    job = pipeline.intake(conn, ev)
    assert await pipeline.run_one(conn, settings, models)
    return ev, job


async def test_capture_to_graph(conn, settings, models, sample_text):
    ev, job = await _ingest(conn, settings, models, sample_text)
    assert job is not None
    assert pipeline.intake(conn, ev) is None  # duplicate is ignored

    doc = conn.execute("SELECT * FROM documents").fetchone()
    assert doc["kind"] == "capture" and doc["title"] == "Pricing idea"
    assert doc["source_key"] == "capture:2cc820fc-7597-4c15-a852-9a2e1a753250"
    n_chunks = conn.execute("SELECT count(*) n FROM chunks").fetchone()["n"]
    n_emb = conn.execute("SELECT count(*) n FROM chunk_embeddings").fetchone()["n"]
    assert n_chunks >= 1 and n_emb == n_chunks
    assert conn.execute("SELECT status FROM jobs").fetchone()["status"] == "done"

    ds = rdfstore.dataset(conn)
    node = iri("doc", doc["id"])
    topics = {str(r.l) for r in ds.query(SPARQL_PREFIXES + f"SELECT ?l WHERE {{ <{node}> dcterms:subject ?t . ?t skos:prefLabel ?l }}")}
    assert topics == {"Pricing idea", "Work", "Pricing"}
    people = {str(r.n) for r in ds.query(SPARQL_PREFIXES + f"SELECT ?n WHERE {{ <{node}> schema:mentions ?p . ?p a schema:Person ; schema:name ?n }}")}
    assert people == {"Priya Shah"}  # "I" filtered
    orgs = {str(r.n) for r in ds.query(SPARQL_PREFIXES + f"SELECT ?n WHERE {{ <{node}> schema:mentions ?p . ?p a schema:Organization ; schema:name ?n }}")}
    assert orgs == {"Acme Ltd"}
    # provenance: one structure graph and one extraction graph
    prov = list(ds.query(SPARQL_PREFIXES + f"SELECT ?g ?x WHERE {{ ?g prov:wasDerivedFrom <{node}> ; prov:wasGeneratedBy/wk:extractor ?x }}"))
    assert sorted(str(r.x) for r in prov) == ["llm-entities/2", "structure/1"]
    # "Work" was a seeded topic, so it isn't proposed; "Pricing" is new, so it is
    status = {str(r.l): r.s for r in ds.query(SPARQL_PREFIXES + "SELECT ?l ?s WHERE { ?t skos:prefLabel ?l OPTIONAL { ?t wk:status ?s } }")}
    assert status["Work"] is None and str(status["Pricing"]) == "proposed"
    conn.commit()


async def test_edited_capture_replaces_document(conn, settings, models, sample_text):
    await _ingest(conn, settings, models, sample_text)
    doc_id = conn.execute("SELECT id FROM documents").fetchone()["id"]
    quads_before = conn.execute("SELECT count(*) n FROM quads").fetchone()["n"]
    models.extractor.extraction = {**models.extractor.extraction, "people": [{"name": "priya shah", "about": "x"}]}
    await _ingest(conn, settings, models, sample_text + "\n## Summary\n\nTry usage pricing.\n")
    docs = conn.execute("SELECT id, body FROM documents").fetchall()
    assert len(docs) == 1 and docs[0]["id"] == doc_id and "Try usage pricing" in docs[0]["body"]
    # same person resolved case-insensitively, old graphs dropped, no growth beyond the new facts
    n_people = conn.execute(
        "SELECT count(DISTINCT s) n FROM quads WHERE p = %s AND o = %s",
        (rdfstore.encode(RDF.type), rdfstore.encode(SCHEMA.Person)),
    ).fetchone()["n"]
    assert n_people == 1
    ds = rdfstore.dataset(conn)
    graphs = list(ds.query(SPARQL_PREFIXES + f"SELECT ?g WHERE {{ ?g prov:wasDerivedFrom <{iri('doc', doc_id)}> }}"))
    assert len(graphs) == 2
    assert conn.execute("SELECT count(*) n FROM quads").fetchone()["n"] <= quads_before + 4
    conn.commit()


async def test_generic_event_and_private_routing(conn, settings, sample_text):
    cloud = FakeChat()
    cloud.local = False
    local = FakeChat(extraction={"topics": ["Health"], "people": [], "organizations": [], "places": []})
    from wakari.models import HashEmbedder, Models

    models = Models(embedder=HashEmbedder(), chat=cloud, extractor=cloud, local_chat=local)
    settings.config_dir = settings.inbox_dir.parent / "config"
    settings.config_dir.mkdir()
    (settings.config_dir / "ingest.yaml").write_text("- app: example-fitness\n  tier: extract\n")
    ev = events.validate(events.fill_defaults({
        "type": "org.example.fitness.workout.completed.v1", "sensitivity": "private",
        "data": {"text": "Morning 5k run, 31 minutes.", "distance_m": 5120},
    }, "example-fitness"))
    pipeline.intake(conn, ev)
    assert await pipeline.run_one(conn, settings, models)
    doc = conn.execute("SELECT * FROM documents").fetchone()
    assert doc["kind"] == "observation" and doc["sensitivity"] == "private"
    assert cloud.prompts == [] and len(local.prompts) == 1  # private never went to the cloud model

    # ephemeral events are stored but not processed
    eph = events.validate(events.fill_defaults({"type": "org.example.home.door.opened.v1", "retention": "ephemeral", "data": {}}, "example-home"))
    assert pipeline.intake(conn, eph) is None
    assert conn.execute("SELECT count(*) n FROM events").fetchone()["n"] == 2
    conn.commit()


async def test_failed_job_retries(conn, settings, models):
    ev = events.validate(events.fill_defaults({
        "source": "/apps/capture", "type": "wakari.capture.created.v1",
        "data": {"path": "missing.md"},
    }))
    pipeline.intake(conn, ev)
    assert await pipeline.run_one(conn, settings, models)
    job = conn.execute("SELECT * FROM jobs").fetchone()
    assert job["status"] == "queued" and "FileNotFoundError" in job["last_error"] and job["attempts"] == 1


async def test_search_expand_and_answer(conn, settings, models, sample_text):
    await _ingest(conn, settings, models, sample_text)
    other = sample_text.replace("2cc820fc-7597-4c15-a852-9a2e1a753250", "11111111-2222-3333-4444-555555555555") \
        .replace("# Pricing idea", "# Lunch").replace("We should try usage based pricing for the consulting offer.", "Lunch at the canal.")
    await _ingest(conn, settings, models, other, name="other.md")
    hits = await retrieve.search(conn, models.embedder, "consulting offer", 5)
    assert hits and hits[0].title == "Pricing idea"
    assert "keyword" in hits[0].via and "vector" in hits[0].via
    expanded = retrieve.expand(conn, [hits[0].doc_id])
    assert [h.title for h in expanded] == ["Lunch"]  # shares Priya Shah
    ans = await retrieve.answer(conn, models, "What did I think about pricing?")
    assert ans.text == "Usage based pricing [1]." and ans.sources
    assert "[1] Pricing idea" in models.chat.prompts[-1]
    conn.commit()


async def test_inbox_watcher_publishes_new_and_changed(database_url, settings, sample_text):
    from wakari import db

    conn = await db.aconnect(database_url)
    sent = []

    async def publish(ev):
        sent.append(ev)

    import os
    import time

    a = settings.inbox_dir / "a.md"
    a.write_text(sample_text)
    (settings.inbox_dir / ".hidden.md").write_text(sample_text)
    # just written: waits for the file to settle (Capture adds the summary a few seconds later)
    assert await watch_once(conn, settings.inbox_dir, publish, settle=45) == 0
    a.write_text(sample_text + "\n## Summary\n\nx\n")
    old = time.time() - 60
    os.utime(a, (old, old))
    assert await watch_once(conn, settings.inbox_dir, publish, settle=45) == 1
    assert sent[0]["type"] == "wakari.capture.created.v1" and "## Summary" in sent[0]["data"]["markdown"]
    assert await watch_once(conn, settings.inbox_dir, publish, settle=45) == 0
    # a later edit (e.g. summary regenerated) is an update of the same capture
    a.write_text(sample_text + "\n## Summary\n\ny\n")
    os.utime(a, (old + 1, old + 1))
    assert await watch_once(conn, settings.inbox_dir, publish, settle=45) == 1
    assert sent[1]["type"] == "wakari.capture.updated.v1" and sent[0]["id"] != sent[1]["id"]
    assert sent[1]["data"]["capture_id"] == sent[0]["data"]["capture_id"]
    await conn.close()


async def test_older_event_does_not_overwrite_newer(conn, settings, models, sample_text):
    f = settings.inbox_dir / "a.md"
    f.write_text(sample_text)
    old = events.validate(capture_event(f, settings.inbox_dir, f.read_bytes()))
    f.write_text(sample_text + "\n## Summary\n\nNEWER\n")
    new = events.validate(capture_event(f, settings.inbox_dir, f.read_bytes()))
    pipeline.intake(conn, old)
    pipeline.intake(conn, new)
    conn.execute("UPDATE jobs SET status='done' WHERE event_pk = 1")
    conn.commit()
    assert await pipeline.run_one(conn, settings, models)  # newer first
    conn.execute("UPDATE jobs SET status='queued' WHERE event_pk = 1")
    conn.commit()
    assert await pipeline.run_one(conn, settings, models)  # then the older one
    assert "NEWER" in conn.execute("SELECT body FROM documents").fetchone()["body"]


async def test_capture_updated_replaces_document(conn, settings, models, sample_text):
    f = settings.inbox_dir / "a.md"
    f.write_text(sample_text)
    pipeline.intake(conn, events.validate(capture_event(f, settings.inbox_dir, f.read_bytes())))
    assert await pipeline.run_one(conn, settings, models)
    f.write_text(sample_text + "\n## Summary\n\nUPDATED\n")
    upd = events.validate(capture_event(f, settings.inbox_dir, f.read_bytes(), updated=True))
    assert events.subject_for(upd) == "wakari.evt.capture.capture.updated"
    pipeline.intake(conn, upd)
    assert await pipeline.run_one(conn, settings, models)
    docs = conn.execute("SELECT kind, body FROM documents").fetchall()
    assert len(docs) == 1 and docs[0]["kind"] == "capture" and "UPDATED" in docs[0]["body"]
