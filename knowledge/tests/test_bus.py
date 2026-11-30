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
