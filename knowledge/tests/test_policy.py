"""Ingest policy tiers and weekly digests."""

from datetime import datetime, timedelta, timezone

import pytest

from wakari import digest, events, pipeline
from wakari import policy as policy_mod

POLICY = """
- app: example-fitness
  type: "*.record.set.*"
  tier: extract
- app: example-fitness
  tier: log
  digest: fitness
  sensitivity: private
  topic: Fitness
- app: example-telemetry
  tier: ignore
"""


def ev(app, etype, text, when=None, **extra):
    return events.validate(events.fill_defaults({
        "type": etype, "time": (when or datetime.now(timezone.utc)).isoformat().replace("+00:00", "Z"),
        "data": {"text": text, "url": f"https://fitness.example/{text.replace(' ', '-')}"}, **extra}, app))


def test_decisions():
    pol = policy_mod.parse(POLICY)
    d = pol.decide(ev("example-fitness", "org.example.fitness.workout.completed.v1", "run"))
    assert (d.tier, d.digest, d.sensitivity, d.topic) == ("log", "fitness", "private", "Fitness")
    assert pol.decide(ev("example-fitness", "org.example.fitness.record.set.v1", "PR")).tier == "extract"
    assert pol.decide(ev("example-telemetry", "org.example.ping.sent.v1", "x")).tier == "ignore"
    # unknown apps are indexed, never extracted; Wakari's own captures are extracted
    assert pol.decide(ev("someone-new", "org.example.thing.happened.v1", "x")).tier == "index"
    assert pol.decide(ev("capture", "wakari.capture.created.v1", "x")).tier == "extract"
    assert pol.decide(ev("core", "wakari.core.document.indexed.v1", "x")).tier == "ignore"
    # an ephemeral hint caps a filing tier at log
    assert pol.decide(ev("someone-new", "org.example.door.opened.v1", "x", retention="ephemeral")).tier == "log"
    with pytest.raises(ValueError):
        policy_mod.parse("- app: x\n  tier: everything\n")
    with pytest.raises(ValueError):
        policy_mod.parse("- app: x\n  tier: log\n  colour: blue\n")


async def test_fifty_log_events_one_extract_one_digest(conn, settings, models, tmp_path):
    settings.config_dir = tmp_path / "cfg"
    settings.config_dir.mkdir()
    (settings.config_dir / "ingest.yaml").write_text(POLICY)
    pol = policy_mod.load(settings.config_dir)
    last_week = datetime.now(timezone.utc) - timedelta(days=7)
    monday = last_week - timedelta(days=last_week.weekday())
    for i in range(50):
        when = monday.replace(hour=7, minute=0, second=0, microsecond=0) + timedelta(hours=3 * i)
        assert pipeline.intake(conn, ev("example-fitness", "org.example.fitness.workout.completed.v1",
                                        f"Workout {i} done", when), pol) is None  # log: stored, not queued
    pipeline.intake(conn, ev("example-fitness", "org.example.fitness.record.set.v1", "New bench PR 80 kg", monday), pol)
    pipeline.intake(conn, ev("example-telemetry", "org.example.ping.sent.v1", "ping"), pol)  # ignored: not stored
    assert conn.execute("SELECT count(*) n FROM events").fetchone()["n"] == 51
    while await pipeline.run_one(conn, settings, models):
        pass
    conn.commit()
    assert len(models.extractor.prompts) == 1  # only the PR was extracted

    built = await digest.run_due(conn, settings, models)
    conn.commit()
    assert built == [f"digest:example-fitness:fitness:{digest.week_of(monday.date())[0]}"]
    docs = conn.execute("SELECT kind, title, body, sensitivity FROM documents ORDER BY kind").fetchall()
    assert [d["kind"] for d in docs] == ["digest", "observation"]
    d = docs[0]
    assert d["sensitivity"] == "private" and "Example Fitness fitness digest" in d["title"]
    assert "50 events" in d["body"] and "Workout 49 done" in d["body"]
    assert "(https://fitness.example/Workout-0-done)" in d["body"]  # links back
    assert len(models.extractor.prompts) == 1  # the digest is indexed, not extracted

    # nothing new: nothing due; a late event for that week: rebuilt in place
    assert await digest.run_due(conn, settings, models) == []
    pipeline.intake(conn, ev("example-fitness", "org.example.fitness.workout.completed.v1", "Late workout",
                             monday + timedelta(hours=1)), pol)
    assert len(await digest.run_due(conn, settings, models)) == 1
    conn.commit()
    rows = conn.execute("SELECT body FROM documents WHERE kind = 'digest'").fetchall()
    assert len(rows) == 1 and "51 events" in rows[0]["body"]


async def test_link_back_kept(conn, settings, models):
    pipeline.intake(conn, ev("someone-new", "org.example.book.finished.v1", "Finished Dune"))
    assert await pipeline.run_one(conn, settings, models)
    conn.commit()
    d = conn.execute("SELECT content_uri, metadata FROM documents").fetchone()
    assert d["content_uri"] == "https://fitness.example/Finished-Dune" and d["metadata"]["url"] == d["content_uri"]


def test_bus_page_shows_policy(conn, settings, models):
    import psycopg.rows
    from psycopg_pool import ConnectionPool
    from starlette.testclient import TestClient

    from wakari.web.app import create_app

    pipeline.intake(conn, ev("someone-new", "org.example.book.finished.v1", "Finished Dune"))
    pool = ConnectionPool(settings.database_url, min_size=1, max_size=2, open=True, kwargs={"row_factory": psycopg.rows.dict_row})
    with TestClient(create_app(settings, models, pool)) as c:
        r = c.get("/bus", params={"view": "record"})
    pool.close()
    assert "Ingest policy" in r.text and "someone-new" in r.text and "open in app" not in r.text


async def test_app_events_searchable_linked_and_answered(conn, settings, models, tmp_path):
    """The manga case: an indexed+digested app event is searchable at once, extraction ties it to
    the owner, and an unrelated private source doesn't push the answer off the main model."""
    from wakari import entities, rdfstore, retrieve
    from wakari.models import Models
    from wakari.vocab import SPARQL_PREFIXES

    from conftest import FakeChat

    settings.owner_name = "Sam Lee"
    settings.config_dir = tmp_path / "cfg"
    settings.config_dir.mkdir()
    (settings.config_dir / "ingest.yaml").write_text(
        "- app: example-manga\n  type: '*.chapters.read.*'\n  tier: extract\n  digest: reading\n"
        "- app: example-fitness\n  tier: index\n  sensitivity: private\n")
    cloud = FakeChat(extraction={
        "topics": ["Manga"], "people": [], "organizations": [], "places": [],
        "works": [{"name": "The Shiunji Family Children", "existing": "", "about": "manga series"}],
        "relations": [{"subject": "OWNER", "relation": "reading", "object": "The Shiunji Family Children"}],
        "corrections": []}, answer="You read chapters 1-4 of The Shiunji Family Children [1].")
    cloud.local = False
    local = FakeChat(answer="local answer")
    models = Models(embedder=models.embedder, chat=cloud, extractor=cloud, local_chat=local)
    pol = policy_mod.load(settings.config_dir)
    pipeline.intake(conn, ev("example-manga", "org.example.manga.chapters.read.v1",
                             "Read ch. 1-4 of The Shiunji Family Children"), pol)
    pipeline.intake(conn, ev("example-fitness", "org.example.fitness.streak.reached.v1", "Language: 7-day streak"), pol)
    while await pipeline.run_one(conn, settings, models):
        pass
    conn.commit()
    assert conn.execute("SELECT digest FROM events WHERE source = '/apps/example-manga'").fetchone()["digest"] == "reading"
    assert "owner's app" in cloud.prompts[0]  # the extractor is told it's the owner's own activity

    me, _ = entities.owner(conn)
    ds = rdfstore.dataset(conn)
    rows = list(ds.query(SPARQL_PREFIXES + f"SELECT ?n WHERE {{ <{me}> wk:reads ?w . ?w a schema:CreativeWork ; schema:name ?n }}"))
    assert [str(r.n) for r in rows] == ["The Shiunji Family Children"]

    hits = await retrieve.search(conn, models.embedder, "tell me about the manga i have read", 5)
    assert hits and "Shiunji" in hits[0].text and "keyword" in hits[0].via
    ans = await retrieve.answer(conn, models, "tell me about the manga i have read")
    assert ans.model == cloud.name and "Shiunji" in ans.text
    assert all(h.sensitivity != "private" for h in ans.sources)
    assert "The notes belong to Sam Lee" in cloud.prompts[-1] and "app event" in cloud.prompts[-1]
    # a question whose best match is private is answered locally
    ans2 = await retrieve.answer(conn, models, "language streak")
    assert ans2.model == local.name
