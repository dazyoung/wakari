"""NATS JetStream: connecting, the WAKARI_EVENTS stream, and publishing CloudEvents."""

from __future__ import annotations

import logging
from typing import Any

import nats
from nats.js.api import (
    AckPolicy,
    ConsumerConfig,
    DeliverPolicy,
    DiscardPolicy,
    RetentionPolicy,
    StorageType,
    StreamConfig,
)
from nats.js.errors import NotFoundError

from . import events
from .config import Settings

log = logging.getLogger(__name__)

STREAM = "WAKARI_EVENTS"
CONSUMER = "knowledge-core"


async def connect(settings: Settings, name: str):
    kwargs: dict[str, Any] = {"servers": [settings.nats_url], "name": name, "max_reconnect_attempts": -1}
    if settings.nats_user:
        kwargs["user"] = settings.nats_user
        kwargs["password"] = settings.nats_password or ""
    return await nats.connect(**kwargs)


def stream_config() -> StreamConfig:
    # Mirrors deploy/bus/streams/wakari-events.json.
    return StreamConfig(
        name=STREAM,
        description="All Wakari events (CloudEvents 1.0, structured JSON). A 30-day buffer; Postgres is the record.",
        subjects=["wakari.evt.>"],
        retention=RetentionPolicy.LIMITS,
        storage=StorageType.FILE,
        discard=DiscardPolicy.OLD,
        num_replicas=1,
        max_age=30 * 24 * 3600,
        max_bytes=5 * 1024**3,
        max_msg_size=256 * 1024,
        duplicate_window=3600,
        allow_direct=True,
    )


def consumer_config() -> ConsumerConfig:
    # Mirrors deploy/bus/consumers/knowledge-core.json.
    return ConsumerConfig(
        durable_name=CONSUMER,
        description="Knowledge core intake. Acks after the envelope is committed to Postgres.",
        filter_subject="wakari.evt.>",
        deliver_policy=DeliverPolicy.ALL,
        ack_policy=AckPolicy.EXPLICIT,
        ack_wait=60,
        max_deliver=5,
        backoff=[10, 60, 300, 1800],
        max_ack_pending=256,
    )


async def ensure_stream(js) -> None:
    try:
        await js.stream_info(STREAM)
    except NotFoundError:
        log.info("creating stream %s", STREAM)
        await js.add_stream(stream_config())


async def ensure_consumer(js) -> None:
    try:
        await js.consumer_info(STREAM, CONSUMER)
    except NotFoundError:
        log.info("creating consumer %s", CONSUMER)
        await js.add_consumer(STREAM, consumer_config())


async def publish(js, ev: dict[str, Any]) -> None:
    """Publish one CloudEvent and wait for JetStream's ack (de-duplicated by id)."""
    await js.publish(
        events.subject_for(ev),
        events.encode(ev),
        headers={"Nats-Msg-Id": f"{ev['source']}|{ev['id']}", "Content-Type": "application/cloudevents+json"},
    )
