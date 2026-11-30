"""wakari-web: a small explorer for the knowledge base.

Search, ask questions with cited answers, browse topics and people, read documents, and run
SPARQL. Serves on WAKARI_WEB_HOST:WAKARI_WEB_PORT under WAKARI_WEB_BASE_PATH, and works behind a
reverse proxy at a sub-path whether or not the proxy strips the prefix.
"""

from __future__ import annotations

import contextlib
import json
import logging
import re
from datetime import datetime
from pathlib import Path
from typing import Any

import psycopg
import psycopg.rows
from anyio import to_thread
from jinja2 import Environment, FileSystemLoader, select_autoescape
from markdown_it import MarkdownIt
from markupsafe import Markup, escape
from psycopg_pool import ConnectionPool
from rdflib import BNode, Literal, URIRef
from rdflib.namespace import DCTERMS, SKOS
from starlette.applications import Starlette
from starlette.requests import Request
from starlette.responses import FileResponse, HTMLResponse, StreamingResponse, JSONResponse, PlainTextResponse, Response
from starlette.routing import Mount, Route
from starlette.staticfiles import StaticFiles

from .. import graph as graph_mod
from .. import models as models_mod
from .. import bus as bus_mod
from .. import rdfstore, retrieve, system
from . import busview, capture_api, graphview
from ..config import Settings
from ..rdfstore import encode
from ..vocab import PREFIXES, SCHEMA, SPARQL_PREFIXES, iri, iri_parts, set_iri_base

log = logging.getLogger("wakari.web")

HERE = Path(__file__).parent
_md = MarkdownIt("commonmark", {"html": False, "linkify": False}).enable("table")

EXAMPLE_QUERIES = {
    "People and how often they're mentioned": """SELECT ?person ?name (COUNT(DISTINCT ?doc) AS ?mentions) WHERE {
  ?person a schema:Person ; schema:name ?name .
  ?doc schema:mentions ?person .
}
GROUP BY ?person ?name
ORDER BY DESC(?mentions)
LIMIT 50""",
    "Documents by topic": """SELECT ?topic ?label ?doc ?title WHERE {
  ?doc dcterms:subject ?topic ; dcterms:title ?title .
  ?topic skos:prefLabel ?label .
}
ORDER BY ?label
LIMIT 100""",
    "Where a fact came from": """SELECT ?graph ?doc ?extractor ?model ?when WHERE {
  ?graph prov:wasDerivedFrom ?doc ;
         prov:wasGeneratedBy ?act .
  ?act wk:extractor ?extractor ; prov:endedAtTime ?when .
  OPTIONAL { ?act wk:model ?model }
}
ORDER BY DESC(?when)
LIMIT 50""",
    "Everything about one node (DESCRIBE-style)": """SELECT ?p ?o WHERE {
  <urn:wakari:topic:REPLACE_ME> ?p ?o .
}""",
}

_FORBIDDEN = re.compile(r"\b(SERVICE|LOAD|INSERT|DELETE|CLEAR|DROP|CREATE|COPY|MOVE|ADD)\b", re.I)


class BasePathMiddleware:
    """Accept requests with or without the base path, so the app works behind proxies that strip
    the prefix and ones that don't. Links are always generated with the base path."""

    def __init__(self, app, base: str):
        self.app = app
        self.base = base

    async def __call__(self, scope, receive, send):
        if scope["type"] in ("http", "websocket") and self.base:
            path = scope["path"]
            if path == self.base or path.startswith(self.base + "/"):
                scope = dict(scope)
                scope["path"] = path[len(self.base):] or "/"
                scope["raw_path"] = scope["path"].encode()
        await self.app(scope, receive, send)


def _short(node: Any) -> str:
    s = str(node)
    for p, ns in PREFIXES.items():
        if s.startswith(str(ns)):
            return f"{p}:{s[len(str(ns)):]}"
    return s


def create_app(settings: Settings, models: models_mod.Models | None = None, pool: ConnectionPool | None = None,
               nats_client: Any = None) -> Starlette:
    set_iri_base(settings.iri_base)
    rdfstore.warm_up()
    base = settings.web_base_path
    models = models or models_mod.build(settings)
    own_pool = pool is None
    if pool is None:
        pool = ConnectionPool(
            settings.database_url,
            min_size=1,
            max_size=4,
            open=False,
            kwargs={"row_factory": psycopg.rows.dict_row, "options": "-c default_transaction_read_only=on -c statement_timeout=30000"},
        )

    # The explorer reads through a read-only pool; usage counters get one small writable connection.
    counter_pool = ConnectionPool(settings.database_url, min_size=0, max_size=1, open=False,
                                  kwargs={"autocommit": True, "options": "-c statement_timeout=5000"}) if own_pool else None

    async def track(kind: str) -> None:
        def run():
            if counter_pool is not None:
                with counter_pool.connection() as c:
                    system.bump(c, kind)
            else:
                with pool.connection() as c:
                    system.bump(c, kind)
                    c.commit()
        try:
            await to_thread.run_sync(run)
        except Exception as e:  # counters must never break a page
            log.debug("activity counter failed: %s", e)

    env = Environment(loader=FileSystemLoader(HERE / "templates"), autoescape=select_autoescape(["html"]))

    def url(path: str = "/") -> str:
        return base + path

    def node_link(node: Any, label: str | None = None) -> Markup:
        """Link a graph node to its explorer page when it has one."""
        parts = iri_parts(str(node)) if isinstance(node, URIRef) else None
        text = label or (str(node) if isinstance(node, Literal) else _short(node))
        if parts:
            kind, ident = parts
            target = {"doc": "/doc/", "topic": "/topic/", "person": "/entity/person/", "org": "/entity/org/",
                      "place": "/entity/place/", "work": "/entity/work/", "chunk": "/chunk/", "attachment": "/attachment/"}.get(kind)
            if target:
                return Markup('<a href="{}">{}</a>').format(url(target + ident), text)
        return Markup("<span>{}</span>").format(text)

    def fmt_date(d: Any) -> str:
        if isinstance(d, datetime):
            return d.strftime("%-d %b %Y, %H:%M")
        return str(d or "")

    def render_md(text: str) -> Markup:
        return Markup(_md.render(text or ""))

    env.globals.update(url=url, node_link=node_link, site_title=settings.web_title, fmt_date=fmt_date, md=render_md)

    def fmt_bytes(n: Any) -> str:
        if n is None:
            return ""
        n = float(n)
        for unit in ("B", "KB", "MB", "GB", "TB"):
            if n < 1024 or unit == "TB":
                return f"{n:.0f} {unit}" if unit == "B" else f"{n:.1f} {unit}"
            n /= 1024
        return ""

    def fmt_num(n: Any) -> str:
        return f"{n:,}" if isinstance(n, int) else str(n if n is not None else "")

    env.globals.update(fmt_bytes=fmt_bytes, fmt_num=fmt_num)

    def page(name: str, request: Request, **ctx: Any) -> HTMLResponse:
        return HTMLResponse(env.get_template(name).render(request=request, **ctx))

    async def db(fn, *args):
        def run():
            with pool.connection() as conn:
                return fn(conn, *args)
        return await to_thread.run_sync(run)

    # -- queries ----------------------------------------------------------------------------------

    def q_overview(conn):
        counts = conn.execute(
            "SELECT (SELECT count(*) FROM documents) AS docs, (SELECT count(*) FROM chunks) AS chunks, "
            "(SELECT count(*) FROM quads) AS triples, (SELECT count(*) FROM jobs WHERE status IN ('queued','running')) AS pending, "
            "(SELECT count(*) FROM jobs WHERE status = 'failed') AS failed"
        ).fetchone()
        recent = conn.execute(
            "SELECT id, title, kind, created_at, left(body, 400) AS preview FROM documents "
            "ORDER BY created_at DESC NULLS LAST LIMIT 12"
        ).fetchall()
        return counts, recent, q_topics(conn, 12), q_entities(conn, SCHEMA.Person, 12)

    def q_topics(conn, limit: int | None = None):
        rows = conn.execute(
            """
            SELECT t.s AS node, t.o AS label, count(DISTINCT d.s) AS docs,
                   bool_or(st.o IS NOT NULL) AS proposed
            FROM quads t
            LEFT JOIN quads d ON d.p = %(subject)s AND d.o_md5 = md5(t.s)::uuid AND d.o = t.s
            LEFT JOIN quads st ON st.s = t.s AND st.p = %(status)s
            WHERE t.p = %(label)s AND t.g = %(ents)s AND t.s <> %(scheme)s
            GROUP BY t.s, t.o ORDER BY count(DISTINCT d.s) DESC, t.o
            """ + (" LIMIT %(limit)s" if limit else ""),
            {"subject": encode(DCTERMS.subject), "label": encode(SKOS.prefLabel), "ents": encode(graph_mod.ENTITIES_GRAPH),
             "scheme": encode(graph_mod.TOPIC_SCHEME), "status": encode(PREFIXES["wk"].status), "limit": limit},
        ).fetchall()
        return [{"node": rdfstore.decode(r["node"]), "label": str(rdfstore.decode(r["label"])), "docs": r["docs"],
                 "proposed": r["proposed"]} for r in rows]

    def q_entities(conn, rdf_type: URIRef, limit: int | None = None):
        rows = conn.execute(
            """
            SELECT n.s AS node, n.o AS name, count(DISTINCT m.s) AS docs
            FROM quads ty
            JOIN quads n ON n.s = ty.s AND n.g = ty.g AND n.p = %(name)s
            LEFT JOIN quads m ON m.p = %(mentions)s AND m.o_md5 = md5(n.s)::uuid AND m.o = n.s
            WHERE ty.p = %(type)s AND ty.o = %(cls)s AND ty.g = %(ents)s
            GROUP BY n.s, n.o HAVING count(DISTINCT m.s) > 0
              OR EXISTS (SELECT 1 FROM quads r WHERE r.o_md5 = md5(n.s)::uuid AND r.o = n.s AND r.g <> %(ents)s)
              OR EXISTS (SELECT 1 FROM quads u WHERE u.s = n.s AND u.p = %(owner)s)
            ORDER BY count(DISTINCT m.s) DESC, n.o
            """ + (" LIMIT %(limit)s" if limit else ""),
            {"name": encode(SCHEMA.name), "mentions": encode(SCHEMA.mentions), "type": encode(URIRef(str(PREFIXES["rdf"]) + "type")),
             "cls": encode(rdf_type), "ents": encode(graph_mod.ENTITIES_GRAPH), "limit": limit,
             "owner": encode(PREFIXES["wk"].isOwner)},
        ).fetchall()
        return [{"node": rdfstore.decode(r["node"]), "name": str(rdfstore.decode(r["name"])), "docs": r["docs"]} for r in rows]

    def docs_linked(conn, node: URIRef, predicate: URIRef):
        rows = conn.execute(
            "SELECT DISTINCT q.s FROM quads q WHERE q.p = %s AND q.o_md5 = md5(%s)::uuid AND q.o = %s",
            (encode(predicate), encode(node), encode(node)),
        ).fetchall()
        ids = [iri_parts(r["s"][1:-1])[1] for r in rows if iri_parts(r["s"][1:-1]) and iri_parts(r["s"][1:-1])[0] == "doc"]
        if not ids:
            return []
        return conn.execute(
            "SELECT id, title, kind, created_at, left(body, 300) AS preview FROM documents WHERE id = ANY(%s) "
            "ORDER BY created_at DESC NULLS LAST", (ids,),
        ).fetchall()

    def related(conn, doc_ids: list[str], exclude: URIRef):
        """Topics and people that co-occur with these documents."""
        if not doc_ids:
            return [], []
        ds = rdfstore.dataset(conn)
        values = " ".join(f"<{iri('doc', d)}>" for d in doc_ids)
        q = SPARQL_PREFIXES + f"""
        SELECT ?n ?label ?kind (COUNT(DISTINCT ?doc) AS ?c) WHERE {{
          VALUES ?doc {{ {values} }}
          {{ ?doc dcterms:subject ?n . ?n skos:prefLabel ?label . BIND("topic" AS ?kind) }}
          UNION
          {{ ?doc schema:mentions ?n . ?n a schema:Person ; schema:name ?label . BIND("person" AS ?kind) }}
          FILTER (?n != <{exclude}>)
        }} GROUP BY ?n ?label ?kind ORDER BY DESC(?c) ?label LIMIT 40"""
        topics, people = [], []
        for r in ds.query(q):
            item = {"node": r.n, "label": str(r.label), "count": int(r.c)}
            (topics if str(r.kind) == "topic" else people).append(item)
        return topics, people

    def label_of(conn, node: URIRef) -> tuple[str | None, list[tuple[Any, Any]]]:
        rows = conn.execute("SELECT DISTINCT p, o FROM quads WHERE s = %s ORDER BY p", (encode(node),)).fetchall()
        props = [(rdfstore.decode(r["p"]), rdfstore.decode(r["o"])) for r in rows]
        label = None
        for p, o in props:
            if p in (SKOS.prefLabel, SCHEMA.name, DCTERMS.title):
                label = str(o)
                break
        return label, props

    # -- handlers ---------------------------------------------------------------------------------

    async def home(request: Request):
        await track("page view")
        counts, recent, topics, people = await db(q_overview)
        return page("home.html", request, counts=counts, recent=recent, topics=topics, people=people,
                    chat=models.chat.name if models.chat else None, embed=models.embedder.name)

    async def search(request: Request):
        q = request.query_params.get("q", "").strip()
        hits: list[retrieve.Hit] = []
        if q:
            await track("search")
            def run(conn):
                import asyncio
                return asyncio.run(retrieve.search(conn, models.embedder, q, 20))
            hits = await db(run)
        return page("search.html", request, q=q, hits=hits)

    async def ask(request: Request):
        q = request.query_params.get("q", "").strip()
        result = None
        error = None
        if q:
            await track("ask")

            def run(conn):
                import asyncio
                return asyncio.run(retrieve.answer(conn, models, q))
            try:
                result = await db(run)
            except Exception as e:
                log.exception("ask failed")
                error = f"{type(e).__name__}: {e}"
        answer_html = None
        if result is not None:
            html = _md.render(result.text)
            n = len(result.sources)
            answer_html = Markup(re.sub(
                r"\[(\d+)\]",
                lambda m: f'<a class="cite" href="#src-{m.group(1)}">[{m.group(1)}]</a>' if 1 <= int(m.group(1)) <= n else m.group(0),
                html,
            ))
        return page("ask.html", request, q=q, result=result, answer_html=answer_html, error=error)

    async def doc(request: Request):
        doc_id = request.path_params["id"]

        def run(conn):
            d = conn.execute("SELECT * FROM documents WHERE id = %s", (doc_id,)).fetchone()
            if d is None:
                return None
            node = iri("doc", doc_id)
            chunks = conn.execute("SELECT id, position, text FROM chunks WHERE document_id = %s ORDER BY position", (doc_id,)).fetchall()
            ds = rdfstore.dataset(conn)
            facts = ds.query(SPARQL_PREFIXES + f"""
              SELECT ?p ?o ?g WHERE {{ GRAPH ?g {{ <{node}> ?p ?o }} }} ORDER BY ?p""")
            links = []
            for r in ds.query(SPARQL_PREFIXES + f"""
              SELECT ?rel ?n ?label WHERE {{
                {{ <{node}> dcterms:subject ?n . ?n skos:prefLabel ?label . BIND("Topic" AS ?rel) }}
                UNION {{ <{node}> schema:mentions ?n . ?n schema:name ?label . ?n a ?t .
                         VALUES (?t ?rel) {{ (schema:Person "Person") (schema:Organization "Organisation") (schema:Place "Place") }} }}
              }} ORDER BY ?rel ?label"""):
                links.append({"rel": str(r.rel), "node": r.n, "label": str(r.label)})
            atts = conn.execute(
                "SELECT id, name, mediatype, bytes, blob_path, extract_method, error, length(text) AS text_len, "
                "left(text, 600) AS preview FROM attachments WHERE document_id = %s ORDER BY position", (doc_id,)
            ).fetchall()
            prov = list(ds.query(SPARQL_PREFIXES + f"""
              SELECT ?g ?extractor ?model ?when WHERE {{
                ?g prov:wasDerivedFrom <{node}> ; prov:wasGeneratedBy ?a .
                ?a wk:extractor ?extractor ; prov:endedAtTime ?when . OPTIONAL {{ ?a wk:model ?model }}
              }}"""))
            return d, chunks, [(r.p, r.o, r.g) for r in facts], links, prov, atts

        res = await db(run)
        await track("page view")
        if res is None:
            return page("notfound.html", request, what="document")
        d, chunks, facts, links, prov, atts = res
        return page("doc.html", request, d=d, chunks=chunks, facts=facts, links=links, prov=prov, short=_short,
                    attachments=atts, doc_iri=str(iri("doc", doc_id)))

    async def attachment(request: Request):
        def run(conn):
            return conn.execute("SELECT name, mediatype, blob_path FROM attachments WHERE id = %s",
                                (request.path_params["id"],)).fetchone()
        a = await db(run)
        if a is None or not a["blob_path"] or settings.blob_dir is None:
            return page("notfound.html", request, what="attachment")
        path = (settings.blob_dir / a["blob_path"]).resolve()
        if settings.blob_dir.resolve() not in path.parents or not path.is_file():
            return page("notfound.html", request, what="attachment")
        await track("attachment download")
        mediatype = a["mediatype"] or "application/octet-stream"
        inline = mediatype.startswith("image/") or mediatype in {"application/pdf", "text/plain"}
        return FileResponse(path, media_type=mediatype, filename=a["name"],
                            content_disposition_type="inline" if inline else "attachment",
                            headers={"X-Content-Type-Options": "nosniff", "Content-Security-Policy": "sandbox"})

    async def chunk(request: Request):
        def run(conn):
            return conn.execute("SELECT document_id FROM chunks WHERE id = %s", (request.path_params["id"],)).fetchone()
        r = await db(run)
        if r is None:
            return page("notfound.html", request, what="chunk")
        return Response(status_code=303, headers={"location": url(f"/doc/{r['document_id']}#chunk-{request.path_params['id']}")})

    async def topics(request: Request):
        rows = await db(q_topics)
        return page("topics.html", request, topics=rows)

    async def topic(request: Request):
        node = iri("topic", request.path_params["id"])

        def run(conn):
            label, props = label_of(conn, node)
            docs = docs_linked(conn, node, DCTERMS.subject)
            t, p = related(conn, [d["id"] for d in docs], node)
            return label, props, docs, t, p

        label, props, docs, rel_topics, rel_people = await db(run)
        if label is None:
            return page("notfound.html", request, what="topic")
        return page("entity.html", request, kind="Topic", label=label, node=node, props=props, docs=docs,
                    rel_topics=rel_topics, rel_people=rel_people, short=_short)

    async def people(request: Request):
        def run(conn):
            return (q_entities(conn, SCHEMA.Person), q_entities(conn, SCHEMA.Organization), q_entities(conn, SCHEMA.Place),
                    q_entities(conn, SCHEMA.CreativeWork))
        ppl, orgs, places, works = await db(run)
        return page("people.html", request, people=ppl, orgs=orgs, places=places, works=works)

    async def entity(request: Request):
        kind = request.path_params["kind"]
        if kind not in {"person", "org", "place", "work"}:
            return page("notfound.html", request, what="page")
        node = iri(kind, request.path_params["id"])

        def run(conn):
            label, props = label_of(conn, node)
            docs = docs_linked(conn, node, SCHEMA.mentions)
            if not docs:
                docs = docs_linked(conn, node, SCHEMA.author)
            t, p = related(conn, [d["id"] for d in docs], node)
            history = conn.execute(
                "SELECT c.summary, c.applied_at, c.reverted_at, c.document_id, d.title FROM corrections c "
                "LEFT JOIN documents d ON d.id = c.document_id WHERE c.args::text LIKE %s ORDER BY c.applied_at",
                (f'%{node}%',),
            ).fetchall()
            return label, props, docs, t, p, history

        label, props, docs, rel_topics, rel_people, history = await db(run)
        if label is None:
            return page("notfound.html", request, what=kind)
        title = {"person": "Person", "org": "Organisation", "place": "Place", "work": "Book, series or film"}[kind]
        is_owner = any(str(p) == str(PREFIXES["wk"].isOwner) for p, _ in props)
        return page("entity.html", request, kind=("You" if is_owner else title), label=label, node=node, props=props,
                    docs=docs, rel_topics=rel_topics, rel_people=rel_people, short=_short, history=history)

    async def sparql(request: Request):
        if request.method == "POST":
            form = await request.form()
            query = str(form.get("query", ""))
            fmt = str(form.get("format", "html"))
        else:
            query = request.query_params.get("query", "")
            fmt = request.query_params.get("format", "html")
        result = None
        error = None
        if query.strip():
            await track("sparql")
            try:
                result = await db(run_sparql, query)
            except Exception as e:
                error = f"{type(e).__name__}: {e}"
        if fmt == "json":
            if error:
                return JSONResponse({"error": error}, status_code=400)
            return Response(result["json"] if result else "{}", media_type="application/sparql-results+json")
        return page("sparql.html", request, query=query or EXAMPLE_QUERIES["People and how often they're mentioned"],
                    result=result, error=error, examples=EXAMPLE_QUERIES, prefixes=SPARQL_PREFIXES)

    async def system_page(request: Request):
        await track("page view")

        def run(conn):
            return {
                "counts": system.counts(conn),
                "storage": system.storage(conn),
                "access": system.access(conn),
                "activity": system.activity(conn),
                "queue": system.queue(conn),
            }

        data = await db(run)
        data["blobs"] = await to_thread.run_sync(system.blob_store, settings.blob_dir)
        data["bus"] = await to_thread.run_sync(system.bus, settings.nats_monitor_url)
        data["models"] = {"embed": models.embedder.name, "chat": models.chat.name if models.chat else None,
                          "extract": models.extractor.name if models.extractor else None}
        return page("system.html", request, **data)

    nats_state: dict[str, Any] = {"nc": nats_client, "lock": None}

    async def get_nats():
        if nats_state["nc"] is not None and nats_state["nc"].is_connected:
            return nats_state["nc"]
        if nats_state["lock"] is None:
            import asyncio
            nats_state["lock"] = asyncio.Lock()
        async with nats_state["lock"]:
            if nats_state["nc"] is None or nats_state["nc"].is_closed:
                import asyncio
                nats_state["nc"] = await asyncio.wait_for(bus_mod.connect(settings, "wakari-web"), timeout=5)
        return nats_state["nc"]

    async def bus_page(request: Request):
        await track("page view")
        qp = request.query_params
        view = "record" if qp.get("view") == "record" else "stream"
        pattern = busview.clean_pattern(qp.get("subject"))
        source = qp.get("source", "").strip()[:100]
        text = qp.get("q", "").strip()[:200]
        before = int(qp["before"]) if qp.get("before", "").isdigit() else None
        error = None
        browse: dict[str, Any] = {"rows": [], "next_before": None}
        if view == "stream":
            try:
                nc = await get_nats()
                browse = await busview.browse_stream(nc, pattern, source, text, 50, before)
            except Exception as e:
                error = f"Event bus unreachable: {type(e).__name__}: {e}"
        else:
            browse = await db(busview.browse_record, pattern, source, text, 50, before)

        def extra(conn):
            busview.annotate(conn, browse["rows"])
            return busview.recent_stats(conn)

        stats = await db(extra)
        monitor = await to_thread.run_sync(system.bus, settings.nats_monitor_url)
        from .. import policy as policy_mod

        def ignored_today(conn):
            row = conn.execute("SELECT n FROM activity WHERE day = current_date AND kind = 'events ignored by policy'").fetchone()
            return row["n"] if row else 0

        ignored = await db(ignored_today)
        return page("bus.html", request, view=view, pattern=pattern, source=source, text=text, browse=browse,
                    stats=stats, monitor=monitor, error=error, ignored=ignored,
                    policy_source=policy_mod.load(settings.config_dir).source)

    async def bus_live(request: Request):
        pattern = busview.clean_pattern(request.query_params.get("subject"))
        if not pattern.startswith("wakari."):
            pattern = "wakari.evt.>"
        try:
            nc = await get_nats()
        except Exception as e:
            return PlainTextResponse(f"event bus unreachable: {e}", status_code=503)
        return StreamingResponse(busview.live(nc, pattern, request), media_type="text/event-stream",
                                 headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"})

    async def graph_page(request: Request):
        await track("page view")
        topics_list = await db(q_topics)
        return page("graph.html", request, topics=[t for t in topics_list if t["docs"]],
                    node=request.query_params.get("node", ""), topic=request.query_params.get("topic", ""),
                    query=request.query_params.get("query", ""))

    async def graph_data(request: Request):
        qp = request.query_params
        node, topic, query = qp.get("node"), qp.get("topic"), qp.get("query")
        try:
            if query:
                def run(conn):
                    return graphview.from_sparql(conn, run_sparql(conn, query, limit=500), base)
            elif node:
                if not node.startswith(("urn:", "http://", "https://")):
                    return JSONResponse({"error": "node must be an IRI"}, status_code=400)
                def run(conn):
                    return graphview.neighbours(conn, node, base)
            else:
                def run(conn):
                    return graphview.overview(conn, base, topic=topic or None)
            return JSONResponse(await db(run))
        except Exception as e:
            return JSONResponse({"error": f"{type(e).__name__}: {e}"}, status_code=400)

    async def api_capture(request: Request):
        return await capture_api.handle(request, settings, models.chat_for("personal"), track)

    async def healthz(request: Request):
        def run(conn):
            conn.execute("SELECT 1")
            return True
        try:
            await db(run)
            return JSONResponse({"ok": True})
        except Exception as e:
            return JSONResponse({"ok": False, "error": str(e)}, status_code=503)

    @contextlib.asynccontextmanager
    async def lifespan(app):
        if own_pool:
            pool.open(wait=False)
            counter_pool.open(wait=False)
        try:
            yield
        finally:
            if own_pool:
                pool.close()
                counter_pool.close()
            if nats_state["nc"] is not None and nats_client is None:
                try:
                    await nats_state["nc"].close()
                except Exception:
                    pass

    app = Starlette(
        routes=[
            Route("/", home),
            Route("/search", search),
            Route("/ask", ask),
            Route("/doc/{id}", doc),
            Route("/chunk/{id}", chunk),
            Route("/attachment/{id}", attachment),
            Route("/topics", topics),
            Route("/topic/{id}", topic),
            Route("/people", people),
            Route("/entity/{kind}/{id}", entity),
            Route("/sparql", sparql, methods=["GET", "POST"]),
            Route("/system", system_page),
            Route("/bus", bus_page),
            Route("/graph", graph_page),
            Route("/graph/data", graph_data),
            Route("/bus/live", bus_live),
            Route("/api/capture", api_capture, methods=["POST"]),
            Route("/healthz", healthz),
            Mount("/static", StaticFiles(directory=HERE / "static"), name="static"),
        ],
        lifespan=lifespan,
    )
    return BasePathMiddleware(app, base)  # type: ignore[return-value]


def run_sparql(conn: psycopg.Connection, query: str, limit: int = 1000) -> dict[str, Any]:
    """Run a read-only SPARQL query through rdflib over the Postgres store."""
    import rdflib.plugins.sparql as sparql_mod

    if _FORBIDDEN.search(re.sub(r'"[^"]*"|<[^>]*>|#[^\n]*', "", query)):
        raise ValueError("only read queries (SELECT, ASK, CONSTRUCT, DESCRIBE) without SERVICE are allowed")
    sparql_mod.SPARQL_LOAD_GRAPHS = False  # never fetch FROM <…> graphs over the network
    ds = rdfstore.dataset(conn)
    res = ds.query(SPARQL_PREFIXES + "\n" + query)
    out: dict[str, Any] = {"type": res.type}
    if res.type == "SELECT":
        vars_ = [str(v) for v in (res.vars or [])]
        rows = []
        for i, row in enumerate(res):
            if i >= limit:
                out["truncated"] = True
                break
            rows.append([row[v] for v in vars_])
        out["vars"] = vars_
        out["rows"] = rows
        out["json"] = json.dumps({
            "head": {"vars": vars_},
            "results": {"bindings": [
                {v: _binding(val) for v, val in zip(vars_, r) if val is not None} for r in rows
            ]},
        })
    elif res.type == "ASK":
        out["ask"] = bool(res.askAnswer)
        out["json"] = json.dumps({"head": {}, "boolean": out["ask"]})
    else:
        g = res.graph
        triples = list(g)[:limit]
        out["triples"] = triples
        out["json"] = json.dumps({"head": {"vars": ["s", "p", "o"]}, "results": {"bindings": [
            {"s": _binding(s), "p": _binding(p), "o": _binding(o)} for s, p, o in triples]}})
    return out


def _binding(v: Any) -> dict[str, str]:
    if isinstance(v, URIRef):
        return {"type": "uri", "value": str(v)}
    if isinstance(v, BNode):
        return {"type": "bnode", "value": str(v)}
    d = {"type": "literal", "value": str(v)}
    if isinstance(v, Literal):
        if v.language:
            d["xml:lang"] = v.language
        elif v.datatype:
            d["datatype"] = str(v.datatype)
    return d


def main() -> None:
    import uvicorn

    from ..core import setup_logging

    setup_logging()
    s = Settings.from_env()
    log.info("explorer on http://%s:%s%s/", s.web_host, s.web_port, s.web_base_path)
    uvicorn.run(create_app(s), host=s.web_host, port=s.web_port, log_level="warning", proxy_headers=True)


if __name__ == "__main__":
    main()
