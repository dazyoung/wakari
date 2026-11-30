"""End to end through a real NATS JetStream server. Needs WAKARI_TEST_NATS_URL."""

import asyncio
import os

import pytest

from wakari import bus, events
from wakari.core import intake_loop
from wakari.inbox import capture_event

NATS_URL = os.environ.get("WAKARI_TEST_NATS_URL")
pytestmark = pytest.mark.skipif(not NATS_URL, reason="set WAKARI_TEST_NATS_URL to run bus tests")


async def test_publish_intake_roundtrip(conn, settings, sample_text):
    settings.nats_url = NATS_URL
    nc = await bus.connect(settings, "test")
    js = nc.jetstream()
    try:
        await js.delete_stream(bus.STREAM)
    except Exception:
        pass
    await bus.ensure_stream(js)
    await bus.ensure_consumer(js)

    f = settings.inbox_dir / "a.md"
    f.write_text(sample_text)
    ev = capture_event(f, settings.inbox_dir, f.read_bytes())
    await bus.publish(js, ev)
    await bus.publish(js, ev)  # de-duplicated by JetStream
    await js.publish("wakari.evt.capture.capture.created", b"not json")  # goes to dead letters

    stop = asyncio.Event()
    task = asyncio.create_task(intake_loop(js, settings, stop))
    for _ in range(50):
        n = conn.execute("SELECT (SELECT count(*) FROM events) + (SELECT count(*) FROM dead_letters) AS n").fetchone()["n"]
        conn.commit()
        if n >= 2:
            break
        await asyncio.sleep(0.1)
    stop.set()
    await asyncio.wait_for(task, 10)
    assert conn.execute("SELECT count(*) n FROM events").fetchone()["n"] == 1
    assert conn.execute("SELECT count(*) n FROM jobs").fetchone()["n"] == 1
    assert conn.execute("SELECT count(*) n FROM dead_letters").fetchone()["n"] == 1
    info = await js.consumer_info(bus.STREAM, bus.CONSUMER)
    assert info.num_ack_pending == 0
    await nc.close()


async def test_bus_monitor_stream_view(conn, settings, models, sample_text):
    import psycopg.rows
    from psycopg_pool import ConnectionPool
    from starlette.testclient import TestClient

    from wakari.web.app import create_app

    settings.nats_url = NATS_URL
    nc = await bus.connect(settings, "test")
    js = nc.jetstream()
    try:
        await js.delete_stream(bus.STREAM)
    except Exception:
        pass
    await bus.ensure_stream(js)
    f = settings.inbox_dir / "a.md"
    f.write_text(sample_text)
    await bus.publish(js, capture_event(f, settings.inbox_dir, f.read_bytes()))
    await bus.publish(js, events.fill_defaults({"type": "org.example.fitness.workout.completed.v1", "data": {"text": "5k run"}}, "example-fitness"))
    await nc.close()

    pool = ConnectionPool(settings.database_url, min_size=1, max_size=2, open=True, kwargs={"row_factory": psycopg.rows.dict_row})
    with TestClient(create_app(settings, models, pool)) as c:
        r = c.get("/bus")
        assert "5k run" in r.text and "Pricing idea" in r.text and "not stored" in r.text
        r = c.get("/bus", params={"subject": "wakari.evt.example-fitness.>"})
        assert "5k run" in r.text and "Pricing idea" not in r.text
        r = c.get("/bus", params={"source": "capture"})
        assert "Pricing idea" in r.text and "5k run" not in r.text
    pool.close()
