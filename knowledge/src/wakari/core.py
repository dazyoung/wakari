"""wakari-core: the knowledge core service.

Runs, in one process:
- intake from the `knowledge-core` JetStream consumer into Postgres,
- processing workers (chunk, embed, extract, write the graph),
- the inbox watcher, which publishes Wakari Capture files to the bus.
"""

from __future__ import annotations

import asyncio
import json
import logging
import os
import signal

from nats.errors import TimeoutError as NatsTimeout

from . import bus, db, events, models as models_mod, pipeline
from . import policy as policy_mod
from .config import Settings
from .inbox import watch
from .vocab import set_iri_base

log = logging.getLogger("wakari.core")


def setup_logging() -> None:
    logging.basicConfig(
        level=os.environ.get("WAKARI_LOG_LEVEL", "INFO").upper(),
        format="%(asctime)s %(levelname)s %(name)s: %(message)s",
    )
    logging.getLogger("httpx").setLevel(logging.WARNING)


async def intake_loop(js, settings: Settings, stop: asyncio.Event) -> None:
    sub = await js.pull_subscribe("wakari.evt.>", durable=bus.CONSUMER, stream=bus.STREAM)
    conn = db.connect(settings.database_url)
    try:
        while not stop.is_set():
            try:
                msgs = await sub.fetch(batch=50, timeout=5)
            except NatsTimeout:
                continue
            for msg in msgs:
                try:
                    ev = events.validate(json.loads(msg.data))
                    if msg.subject != events.subject_for(ev):
                        raise events.InvalidEvent("subject", f"{msg.subject} does not match source/type")
                except (ValueError, events.InvalidEvent) as e:
                    log.warning("dead letter on %s: %s", msg.subject, e)
                    pipeline.dead_letter(conn, msg.subject, msg.data, str(e))
                    await msg.ack()
                    continue
                try:
                    pipeline.intake(conn, ev, policy_mod.load(settings.config_dir))
                except Exception:
                    log.exception("intake failed; will be redelivered")
                    conn.rollback()
                    await msg.nak(delay=10)
                    continue
                await msg.ack()
    finally:
        conn.close()


async def run(settings: Settings) -> None:
    set_iri_base(settings.iri_base)
    with db.connect(settings.database_url) as conn:
        applied = db.migrate(conn)
        if applied:
            log.info("applied migrations: %s", ", ".join(applied))

    models = models_mod.build(settings)
    if settings.ollama_pull:
        wanted = []
        if settings.embed_provider == "ollama":
            wanted.append(settings.embed_model)
        if settings.chat_provider == "ollama":
            wanted.append(settings.chat_model)
        if settings.effective_extract_provider == "ollama":
            wanted.append(settings.effective_extract_model)
        if wanted:
            for attempt in range(30):
                try:
                    await models_mod.ollama_ensure(settings, wanted)
                    break
                except Exception as e:
                    log.warning("waiting for Ollama at %s (%s)", settings.ollama_url, e)
                    await asyncio.sleep(min(5 * (attempt + 1), 30))

    nc = await bus.connect(settings, "wakari-core")
    js = nc.jetstream()
    await bus.ensure_stream(js)
    await bus.ensure_consumer(js)
    log.info("connected to %s", settings.nats_url)

    stop = asyncio.Event()
    loop = asyncio.get_running_loop()
    for sig in (signal.SIGINT, signal.SIGTERM):
        try:
            loop.add_signal_handler(sig, stop.set)
        except NotImplementedError:
            pass

    async def publish(ev: dict) -> None:
        await bus.publish(js, ev)

    async def on_indexed(result: pipeline.Processed) -> None:
        ev = events.fill_defaults({
            "source": pipeline.CORE_SOURCE,
            "type": "wakari.core.document.indexed.v1",
            "subject": f"doc/{result.doc_id}",
            "data": {"doc_id": result.doc_id, "chunks": result.chunks, "topics": result.topics, "people": result.people,
                     "text": f"Indexed document {result.doc_id}"},
        })
        await publish(ev)

    tasks = [asyncio.create_task(intake_loop(js, settings, stop), name="intake")]
    for i in range(max(1, settings.workers)):
        tasks.append(asyncio.create_task(pipeline.worker(settings, models, stop, on_indexed), name=f"worker-{i}"))
    from . import digest as digest_mod

    tasks.append(asyncio.create_task(digest_mod.loop(settings, models, stop), name="digests"))
    if settings.inbox_dir:
        wconn = await db.aconnect(settings.database_url)
        tasks.append(asyncio.create_task(watch(wconn, settings.inbox_dir, publish, settings.inbox_poll_seconds, stop,
                                                      settings.inbox_settle_seconds), name="inbox"))
    else:
        log.info("WAKARI_INBOX_DIR not set; inbox watcher off")

    log.info("knowledge core running (embed=%s, chat=%s, extract=%s)", models.embedder.name,
             models.chat.name if models.chat else "off", models.extractor.name if models.extractor else "off")
    done, _ = await asyncio.wait([*tasks, asyncio.create_task(stop.wait())], return_when=asyncio.FIRST_COMPLETED)
    for t in done:
        if t.exception() is not None and not stop.is_set():
            log.error("task %s crashed: %r", t.get_name(), t.exception())
    stop.set()
    for t in tasks:
        t.cancel()
    await asyncio.gather(*tasks, return_exceptions=True)
    await nc.drain()


def main() -> None:
    setup_logging()
    asyncio.run(run(Settings.from_env()))


if __name__ == "__main__":
    main()
