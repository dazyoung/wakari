"""wakari-gateway: HTTP in front of the bus, so anything that can `curl` can publish (event-bus.md §5.1).

POST /v1/events      one CloudEvent (structured or binary mode) or a batch
GET  /v1/whoami      the app id for the bearer token
GET  /healthz
"""

from __future__ import annotations

import asyncio
import contextlib
import hashlib
import hmac
import json
import logging
from typing import Any, Awaitable, Callable

from starlette.applications import Starlette
from starlette.requests import Request
from starlette.responses import JSONResponse
from starlette.routing import Route

from . import bus, events
from .config import Settings

log = logging.getLogger("wakari.gateway")

MAX_BATCH = 100
Publisher = Callable[[dict[str, Any]], Awaitable[None]]


def hash_token(token: str) -> str:
    return hashlib.sha256(token.encode()).hexdigest()


def _app_for_token(tokens: dict[str, str], header: str | None) -> str | None:
    if not header or not header.lower().startswith("bearer "):
        return None
    digest = hash_token(header[7:].strip())
    for app, expected in tokens.items():
        if hmac.compare_digest(digest, expected):
            return app
    return None


def _error(status: int, message: str, field: str | None = None) -> JSONResponse:
    body: dict[str, Any] = {"error": message}
    if field:
        body["field"] = field
    return JSONResponse(body, status_code=status)


def _binary_mode(request: Request, body: bytes) -> dict[str, Any]:
    ev: dict[str, Any] = {}
    for k, v in request.headers.items():
        if k.lower().startswith("ce-"):
            ev[k[3:].lower()] = v
    ctype = request.headers.get("content-type", "application/json").split(";")[0].strip()
    ev["datacontenttype"] = ctype
    if body:
        ev["data"] = json.loads(body) if ctype.endswith("json") else body.decode("utf-8")
    return ev


def create_app(settings: Settings, publisher: Publisher | None = None) -> Starlette:
    state: dict[str, Any] = {"publish": publisher, "nc": None}

    async def startup() -> None:
        if state["publish"] is None:
            nc = await bus.connect(settings, "wakari-gateway")
            js = nc.jetstream()
            state["nc"] = nc

            async def pub(ev: dict[str, Any]) -> None:
                await bus.publish(js, ev)

            state["publish"] = pub
        if not settings.gateway_tokens:
            log.warning("no app tokens configured (WAKARI_GATEWAY_TOKENS); every publish will be refused")

    async def shutdown() -> None:
        if state["nc"] is not None:
            await state["nc"].drain()

    @contextlib.asynccontextmanager
    async def lifespan(app):
        await startup()
        try:
            yield
        finally:
            await shutdown()

    async def healthz(request: Request) -> JSONResponse:
        nc = state["nc"]
        ok = nc is None or nc.is_connected
        return JSONResponse({"ok": ok}, status_code=200 if ok else 503)

    async def whoami(request: Request) -> JSONResponse:
        app = _app_for_token(settings.gateway_tokens, request.headers.get("authorization"))
        if app is None:
            return _error(401, "missing or unknown bearer token")
        return JSONResponse({"app_id": app})

    async def post_events(request: Request) -> JSONResponse:
        app = _app_for_token(settings.gateway_tokens, request.headers.get("authorization"))
        if app is None:
            return _error(401, "missing or unknown bearer token")
        body = await request.body()
        if len(body) > events.MAX_EVENT_BYTES * MAX_BATCH:
            return _error(413, "request too large")
        ctype = request.headers.get("content-type", "").split(";")[0].strip().lower()
        try:
            if ctype == "application/cloudevents-batch+json":
                batch = json.loads(body)
                if not isinstance(batch, list) or not 1 <= len(batch) <= MAX_BATCH:
                    return _error(400, f"batch must be a JSON array of 1 to {MAX_BATCH} events", "envelope")
            elif ctype == "application/cloudevents+json":
                batch = [json.loads(body)]
            elif request.headers.get("ce-specversion"):
                batch = [_binary_mode(request, body)]
            else:
                return _error(415, "use application/cloudevents+json, application/cloudevents-batch+json, or ce-* headers")
        except ValueError:
            return _error(400, "body is not valid JSON", "envelope")

        prepared = []
        for raw in batch:
            if not isinstance(raw, dict):
                return _error(400, "each event must be a JSON object", "envelope")
            ev = events.fill_defaults(raw, app)
            try:
                events.validate(ev)
            except events.InvalidEvent as e:
                return _error(400, e.message, e.field)
            if events.app_id_of(ev["source"]) != app:
                return _error(403, f"this token may only publish as /apps/{app}", "source")
            prepared.append(ev)

        try:
            for ev in prepared:
                await asyncio.wait_for(state["publish"](ev), timeout=10)
        except Exception as e:  # NATS down or slow: safe to retry with the same ids
            log.warning("publish failed: %s", e)
            return _error(503, "event bus unavailable; retry with the same event ids")
        return JSONResponse({"accepted": [ev["id"] for ev in prepared]}, status_code=202)

    return Starlette(
        routes=[
            Route("/healthz", healthz),
            Route("/v1/whoami", whoami),
            Route("/v1/events", post_events, methods=["POST"]),
        ],
        lifespan=lifespan,
    )


def main() -> None:
    import uvicorn

    from .core import setup_logging

    setup_logging()
    s = Settings.from_env()
    uvicorn.run(create_app(s), host=s.gateway_host, port=s.gateway_port, log_level="warning")


if __name__ == "__main__":
    main()
