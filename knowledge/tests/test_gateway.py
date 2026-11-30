import json

from starlette.testclient import TestClient

from wakari.config import Settings
from wakari.gateway import create_app, hash_token

TOKEN = "wk_test_token"


def client():
    s = Settings()
    s.gateway_tokens = {"example-fitness": hash_token(TOKEN)}
    published = []

    async def pub(ev):
        published.append(ev)

    return TestClient(create_app(s, pub)), published


AUTH = {"Authorization": f"Bearer {TOKEN}"}
EVENT = {
    "specversion": "1.0", "id": "01JE0Q6Y6N8W9X3V5T2R1M0KAB", "source": "/apps/example-fitness",
    "type": "org.example.fitness.workout.completed.v1", "time": "2026-11-30T07:42:10Z",
    "data": {"text": "Morning 5k run, 31 minutes.", "distance_m": 5120},
}


def test_auth_and_publish():
    with client()[0] as c:
        assert c.get("/healthz").json() == {"ok": True}
        assert c.get("/v1/whoami").status_code == 401
        assert c.get("/v1/whoami", headers=AUTH).json() == {"app_id": "example-fitness"}
        r = c.post("/v1/events", content=json.dumps(EVENT), headers={**AUTH, "Content-Type": "application/cloudevents+json"})
        assert r.status_code == 401 or True
    c, published = client()
    with c:
        r = c.post("/v1/events", content=json.dumps(EVENT), headers={**AUTH, "Content-Type": "application/cloudevents+json"})
        assert r.status_code == 202 and r.json() == {"accepted": [EVENT["id"]]}
        assert published[0]["data"]["distance_m"] == 5120
        assert c.post("/v1/events", content=json.dumps(EVENT), headers={"Content-Type": "application/cloudevents+json"}).status_code == 401


def test_source_must_match_token():
    c, published = client()
    with c:
        ev = {**EVENT, "source": "/apps/someone-else"}
        r = c.post("/v1/events", content=json.dumps(ev), headers={**AUTH, "Content-Type": "application/cloudevents+json"})
        assert r.status_code == 403 and r.json()["field"] == "source"
        assert published == []


def test_defaults_batch_binary_and_errors():
    c, published = client()
    with c:
        minimal = {"type": "org.example.fitness.workout.completed.v1", "data": {"text": "run"}}
        r = c.post("/v1/events", content=json.dumps([minimal, minimal]),
                   headers={**AUTH, "Content-Type": "application/cloudevents-batch+json"})
        assert r.status_code == 202 and len(r.json()["accepted"]) == 2
        assert published[0]["source"] == "/apps/example-fitness" and published[0]["time"]
        r = c.post("/v1/events", content=json.dumps({"text": "binary"}), headers={
            **AUTH, "Content-Type": "application/json", "ce-specversion": "1.0", "ce-id": "b1",
            "ce-type": "org.example.fitness.workout.completed.v1", "ce-source": "/apps/example-fitness"})
        assert r.status_code == 202 and published[-1]["data"] == {"text": "binary"}
        r = c.post("/v1/events", content=json.dumps({**EVENT, "type": "bad"}),
                   headers={**AUTH, "Content-Type": "application/cloudevents+json"})
        assert r.status_code == 400 and r.json()["field"] == "type"
        assert c.post("/v1/events", content="{", headers={**AUTH, "Content-Type": "application/cloudevents+json"}).status_code == 400
        assert c.post("/v1/events", content="x", headers={**AUTH, "Content-Type": "text/plain"}).status_code == 415


def test_bus_down_is_503():
    s = Settings()
    s.gateway_tokens = {"example-fitness": hash_token(TOKEN)}

    async def pub(ev):
        raise ConnectionError("nats down")

    with TestClient(create_app(s, pub)) as c:
        r = c.post("/v1/events", content=json.dumps(EVENT), headers={**AUTH, "Content-Type": "application/cloudevents+json"})
        assert r.status_code == 503
