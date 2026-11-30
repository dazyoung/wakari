import psycopg
import psycopg.rows
import pytest
from psycopg_pool import ConnectionPool
from starlette.testclient import TestClient

from wakari import events, pipeline
from wakari.inbox import capture_event
from wakari.web.app import create_app


@pytest.fixture
async def loaded(conn, settings, models, sample_text):
    f = settings.inbox_dir / "a.md"
    f.write_text(sample_text)
    pipeline.intake(conn, events.validate(capture_event(f, settings.inbox_dir, f.read_bytes())))
    assert await pipeline.run_one(conn, settings, models)
    conn.commit()
    return conn.execute("SELECT id FROM documents").fetchone()["id"]


@pytest.fixture
def web(settings, models):
    settings.web_base_path = "/wakari"
    pool = ConnectionPool(settings.database_url, min_size=1, max_size=2, open=True, kwargs={"row_factory": psycopg.rows.dict_row})
    with TestClient(create_app(settings, models, pool)) as c:
        yield c
    pool.close()


def test_pages(web, loaded):
    for prefix in ("/wakari", ""):  # with and without the proxy prefix
        r = web.get(prefix + "/")
        assert r.status_code == 200 and "Pricing idea" in r.text
        assert 'href="/wakari/static/style.css"' in r.text
    assert web.get("/wakari/static/style.css").status_code == 200
    r = web.get("/wakari/search", params={"q": "consulting"})
    assert "Pricing idea" in r.text and f"/wakari/doc/{loaded}" in r.text
    r = web.get("/wakari/ask", params={"q": "pricing?"})
    assert 'class="cite" href="#src-1"' in r.text and 'id="src-1"' in r.text
    r = web.get(f"/wakari/doc/{loaded}")
    assert "Priya Shah" in r.text and "llm-entities/1" in r.text
    r = web.get("/wakari/people")
    assert "Priya Shah" in r.text and "Acme Ltd" in r.text
    person_link = r.text.split('href="/wakari/entity/person/')[1].split('"')[0]
    r = web.get(f"/wakari/entity/person/{person_link}")
    assert r.status_code == 200 and "Pricing idea" in r.text and "Pricing" in r.text
    r = web.get("/wakari/topics")
    topic_link = r.text.split('href="/wakari/topic/')[1].split('"')[0]
    assert web.get(f"/wakari/topic/{topic_link}").status_code == 200
    assert "Not found" in web.get("/wakari/doc/nope").text
    assert web.get("/wakari/healthz").json() == {"ok": True}


def test_sparql(web, loaded):
    r = web.post("/wakari/sparql", data={"query": "SELECT ?n WHERE { ?p a schema:Person ; schema:name ?n }"})
    assert "Priya Shah" in r.text
    r = web.post("/wakari/sparql", data={"query": "ASK { ?p a schema:Person }", "format": "json"})
    assert r.json()["boolean"] is True
    r = web.post("/wakari/sparql", data={"query": "SELECT ?n WHERE { ?p schema:name ?n }", "format": "json"})
    names = {b["n"]["value"] for b in r.json()["results"]["bindings"]}
    assert "Priya Shah" in names
    r = web.post("/wakari/sparql", data={"query": "SELECT * WHERE { SERVICE <http://example.org/sparql> { ?s ?p ?o } }"})
    assert "only read queries" in r.text
    r = web.post("/wakari/sparql", data={"query": "DELETE WHERE { ?s ?p ?o }", "format": "json"})
    assert r.status_code == 400
    r = web.post("/wakari/sparql", data={"query": "CONSTRUCT { ?p schema:name ?n } WHERE { ?p schema:name ?n }"})
    assert r.status_code == 200 and "Priya Shah" in r.text
