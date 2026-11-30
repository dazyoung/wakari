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
    assert "Priya Shah" in r.text and "llm-entities/2" in r.text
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


def test_system_page(web, loaded, conn):
    web.get("/wakari/search", params={"q": "pricing"})
    web.get("/wakari/ask", params={"q": "pricing?"})
    r = web.get("/wakari/system")
    assert r.status_code == 200
    for text in ("Space used", "documents", "quads", "Processing queue", "Database access", "Cache hit ratio",
                 "Search", "Ask", "Documents indexed", "Not configured"):
        assert text in r.text, text
    kinds = {row["kind"]: row["n"] for row in conn.execute("SELECT kind, n FROM activity").fetchall()}
    assert kinds["search"] >= 1 and kinds["ask"] >= 1


def test_bus_page_record_view(web, loaded, conn):
    conn.execute("INSERT INTO dead_letters (subject, payload, error) VALUES ('wakari.evt.x.y.z', 'garbage', 'envelope: not JSON')")
    conn.commit()
    r = web.get("/wakari/bus", params={"view": "record", "subject": "wakari.evt.capture.>"})
    assert r.status_code == 200
    assert "wakari.evt.capture.capture.created" in r.text and "Pricing idea" in r.text
    assert "done" in r.text and f"/wakari/doc/{loaded}" in r.text  # job status and resulting document
    assert "garbage" in r.text  # dead letters
    r = web.get("/wakari/bus", params={"view": "record", "source": "/apps/nobody"})
    assert "No matching events" in r.text


def test_graph_view(web, loaded):
    assert web.get("/wakari/graph").status_code == 200
    for js in ("cytoscape-3.35.0.min.js", "layout-base-2.0.1.js", "cose-base-2.2.0.js", "cytoscape-fcose-2.2.0.js"):
        assert web.get(f"/wakari/static/vendor/{js}").status_code == 200
    data = web.get("/wakari/graph/data").json()
    kinds = {n["data"]["kind"] for n in data["nodes"]}
    assert {"doc", "person", "topic", "org"} <= kinds
    labels = {e["data"]["label"] for e in data["edges"]}
    assert {"mentions", "about"} <= labels
    person = next(n["data"] for n in data["nodes"] if n["data"]["kind"] == "person")
    assert person["label"] == "Priya Shah" and person["page"].startswith("/wakari/entity/person/")
    nb = web.get("/wakari/graph/data", params={"node": person["id"]}).json()
    assert any(n["data"]["kind"] == "doc" for n in nb["nodes"])
    topic = next(n["data"]["id"] for n in data["nodes"] if n["data"]["kind"] == "topic")
    by_topic = web.get("/wakari/graph/data", params={"topic": topic}).json()
    assert any(n["data"]["kind"] == "doc" for n in by_topic["nodes"])
    q = "SELECT ?doc ?person WHERE { ?doc schema:mentions ?person . ?person a schema:Person }"
    sp = web.get("/wakari/graph/data", params={"query": q}).json()
    assert any(e["data"]["label"] == "?person" for e in sp["edges"])
    assert "error" in web.get("/wakari/graph/data", params={"query": "DELETE WHERE { ?s ?p ?o }"}).json()


def test_capture_api(settings, models, tmp_path):
    from wakari.gateway import hash_token
    from wakari.inbox import parse_capture

    settings.capture_inbox_dir = settings.inbox_dir
    settings.capture_tokens = {"iphone": hash_token("wkc_secret")}
    pool = ConnectionPool(settings.database_url, min_size=1, max_size=2, open=True, kwargs={"row_factory": psycopg.rows.dict_row})
    models.chat.answer = "You want to call the plumber.\n\n- Call the plumber"
    with TestClient(create_app(settings, models, pool)) as c:
        assert c.post("/api/capture", json={"text": "hi"}).status_code == 401
        auth = {"Authorization": "Bearer wkc_secret"}
        assert c.post("/api/capture", json={"text": "  "}, headers=auth).status_code == 400
        r = c.post("/api/capture", json={"text": "Remember to call the plumber about the leak.", "topic": "House"},
                   headers=auth)
        assert r.status_code == 201 and r.json()["title"] == "House"
        r2 = c.post("/api/capture", content="Plain text note from Siri", headers={**auth, "Content-Type": "text/plain",
                                                                                   "Accept": "text/plain"})
        assert r2.status_code == 200 and r2.text.startswith("Saved to Wakari")
    pool.close()
    files = sorted(p for p in settings.inbox_dir.glob("*.md"))
    assert len(files) == 2 and not list(settings.inbox_dir.glob(".*.tmp"))
    cap = parse_capture(next(f for f in files if "house" in f.name).read_text())
    assert cap.front["source"] == "shortcut" and cap.front["device"] == "iphone" and cap.topic == "House"
    assert "plumber about the leak" in cap.sections["Transcript"]
    assert cap.sections["Summary"].startswith("You want to call the plumber")


def test_sparql_aggregates(web, loaded):
    from wakari.web.app import EXAMPLE_QUERIES

    for name, q in EXAMPLE_QUERIES.items():
        if "REPLACE_ME" in q:
            continue
        r = web.post("/wakari/sparql", data={"query": q, "format": "json"})
        assert r.status_code == 200, (name, r.text)
    r = web.post("/wakari/sparql", data={"format": "json", "query":
        "SELECT ?n (COUNT(DISTINCT ?d) AS ?c) WHERE { ?d schema:mentions ?p . ?p schema:name ?n } GROUP BY ?n HAVING (COUNT(?d) > 0) ORDER BY DESC(?c)"})
    rows = {b["n"]["value"]: int(b["c"]["value"]) for b in r.json()["results"]["bindings"]}
    assert rows["Priya Shah"] == 1


def test_prompt_chain(web, loaded):
    r = web.get("/wakari/ask", params={"q": "what about pricing?"})
    assert "Prompt chain" in r.text
    for step in ("Question", "Vector search", "Keyword search", "Fusion", "Graph expansion", "Routing", "Prompt", "Response"):
        assert f"<strong>{step}</strong>" in r.text, step
    assert "System prompt" in r.text and "You answer questions from the user&#39;s own notes" in r.text
    assert "Question: what about pricing?" in r.text  # the exact user prompt
    assert "Usage based pricing [1]." in r.text  # the raw response
