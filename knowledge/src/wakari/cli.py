"""`wakari` command line: setup and maintenance.

    wakari migrate                     create or upgrade the database schema
    wakari import <folder> [--process] ingest Capture Markdown files directly (no bus needed)
    wakari process [--all]             run queued jobs now (or re-process every event)
    wakari bus add-app <app-id>        create a gateway token for an app
    wakari export [--format nquads]    dump the graph (turtle, nquads, trig, json-ld)
    wakari status                      counts, queue and failures
"""

from __future__ import annotations

import argparse
import asyncio
import secrets
import sys
from pathlib import Path

from . import db, events, models as models_mod, pipeline, rdfstore
from . import policy as policy_mod
from .config import Settings
from .inbox import capture_event, scan
from .vocab import set_iri_base


def cmd_migrate(s: Settings, args) -> int:
    with db.connect(s.database_url) as conn:
        applied = db.migrate(conn)
    print("applied: " + (", ".join(applied) if applied else "nothing (up to date)"))
    return 0


def cmd_import(s: Settings, args) -> int:
    root = Path(args.folder).expanduser().resolve()
    files = scan(root)
    queued = 0
    with db.connect(s.database_url) as conn:
        db.migrate(conn)
        for f in files:
            ev = events.validate(capture_event(f, root, f.read_bytes()))  # created; the record de-duplicates
            if pipeline.intake(conn, ev, policy_mod.load(s.config_dir)) is not None:
                queued += 1
    print(f"{len(files)} file(s) found, {queued} new or changed queued")
    if args.process:
        return cmd_process(s, argparse.Namespace(all=False))
    return 0


def cmd_process(s: Settings, args) -> int:
    models = models_mod.build(s)

    async def run() -> int:
        if s.ollama_pull and s.embed_provider == "ollama":
            wanted = [s.embed_model]
            if s.chat_provider == "ollama":
                wanted.append(s.chat_model)
            if s.effective_extract_provider == "ollama":
                wanted.append(s.effective_extract_model)
            await models_mod.ollama_ensure(s, wanted)
        conn = db.connect(s.database_url)
        try:
            if args.all:
                print(f"re-queued {pipeline.requeue_all(conn)} event(s)")
            n = 0
            while await pipeline.run_one(conn, s, models):
                n += 1
            from . import entities

            with conn.transaction():
                removed = entities.gc(conn)
            if removed:
                print(f"removed {removed} entities nothing refers to any more")
            failed = conn.execute("SELECT count(*) AS n FROM jobs WHERE status IN ('failed', 'queued')").fetchone()["n"]
            print(f"processed {n} job(s); {failed} failed or waiting to retry")
            return 0
        finally:
            conn.close()

    return asyncio.run(run())


def cmd_corrections(s: Settings, args) -> int:
    from . import entities

    with db.connect(s.database_url) as conn:
        if args.revert:
            with conn.transaction():
                ok = entities.revert(conn, args.revert)
            print("reverted" if ok else "no such active correction")
            return 0 if ok else 1
        if args.set_owner:
            with conn.transaction():
                node = entities.ensure_owner(conn, args.set_owner)
            print(f"owner: {entities.owner(conn)[1] if node else 'not set'}")
            return 0
        me = entities.owner(conn)
        print(f"owner: {me[1] if me else 'not set'}")
        for r in conn.execute("SELECT c.id, c.applied_at, c.reverted_at, c.summary, d.title FROM corrections c "
                              "LEFT JOIN documents d ON d.id = c.document_id ORDER BY c.applied_at").fetchall():
            state = "reverted" if r["reverted_at"] else "active"
            print(f"{r['id']}  {r['applied_at']:%Y-%m-%d %H:%M}  {state:8}  {r['summary']}  (from: {r['title'] or '-'})")
    return 0


def cmd_digest(s: Settings, args) -> int:
    from . import digest

    models = models_mod.build(s)

    async def run() -> int:
        conn = db.connect(s.database_url)
        try:
            built = await digest.run_due(conn, s, models, include_current=args.now)
            print("\n".join(built) if built else "no digests due")
            return 0
        finally:
            conn.close()

    return asyncio.run(run())


def cmd_policy(s: Settings, args) -> int:
    pol = policy_mod.load(s.config_dir)
    print(f"policy: {pol.source} ({len(pol.rules)} rules incl. defaults)")
    for i, r in enumerate(pol.rules, 1):
        print(f"{i:3}. app={r.app or '*'} type={r.type or '*'} -> {r.tier}"
              + (f" digest={r.digest}" if r.digest else "") + (f" sensitivity>={r.sensitivity}" if r.sensitivity else ""))
    return 0


def cmd_add_device(s: Settings, args) -> int:
    from .gateway import hash_token

    if not events.APP_ID.match(args.device):
        print("device name must be lowercase a-z0-9-, max 32 characters", file=sys.stderr)
        return 2
    token = "wkc_" + secrets.token_urlsafe(32)
    print(f"Token for {args.device} (shown once, keep it somewhere safe):\n\n  {token}\n")
    print("Add this entry to WAKARI_CAPTURE_TOKENS (comma-separated) in your local config:\n")
    print(f"  {args.device}:{hash_token(token)}")
    return 0


def cmd_add_app(s: Settings, args) -> int:
    from .gateway import hash_token

    if not events.APP_ID.match(args.app_id):
        print("app id must be lowercase a-z0-9-, max 32 characters", file=sys.stderr)
        return 2
    token = "wk_" + secrets.token_urlsafe(32)
    print(f"Token for {args.app_id} (shown once, keep it somewhere safe):\n\n  {token}\n")
    print("Add this entry to WAKARI_GATEWAY_TOKENS (comma-separated) in your local config:\n")
    print(f"  {args.app_id}:{hash_token(token)}")
    return 0


def cmd_export(s: Settings, args) -> int:
    with db.connect(s.database_url) as conn:
        ds = rdfstore.dataset(conn)
        data = ds.serialize(format=args.format)
    sys.stdout.write(data if isinstance(data, str) else data.decode())
    return 0


def cmd_status(s: Settings, args) -> int:
    with db.connect(s.database_url) as conn:
        r = conn.execute(
            "SELECT (SELECT count(*) FROM events) ev, (SELECT count(*) FROM documents) docs, "
            "(SELECT count(*) FROM chunks) chunks, (SELECT count(*) FROM quads) quads, "
            "(SELECT count(*) FROM dead_letters) dead"
        ).fetchone()
        jobs = conn.execute("SELECT status, count(*) n FROM jobs GROUP BY status ORDER BY status").fetchall()
        fails = conn.execute("SELECT id, last_error FROM jobs WHERE status='failed' ORDER BY id DESC LIMIT 5").fetchall()
    print(f"events {r['ev']} · documents {r['docs']} · chunks {r['chunks']} · triples {r['quads']} · dead letters {r['dead']}")
    print("jobs: " + (", ".join(f"{j['status']} {j['n']}" for j in jobs) or "none"))
    for f in fails:
        print(f"  failed job {f['id']}: {f['last_error']}")
    return 0


def main(argv: list[str] | None = None) -> int:
    p = argparse.ArgumentParser(prog="wakari", description="Wakari knowledge core tools")
    sub = p.add_subparsers(dest="cmd", required=True)
    sub.add_parser("migrate").set_defaults(fn=cmd_migrate)
    pi = sub.add_parser("import", help="ingest a folder of Capture Markdown files")
    pi.add_argument("folder")
    pi.add_argument("--process", action="store_true", help="also process the queue now")
    pi.set_defaults(fn=cmd_import)
    pp = sub.add_parser("process", help="run queued jobs now")
    pp.add_argument("--all", action="store_true", help="re-process every stored event")
    pp.set_defaults(fn=cmd_process)
    pb = sub.add_parser("bus").add_subparsers(dest="bus_cmd", required=True)
    pa = pb.add_parser("add-app")
    pa.add_argument("app_id")
    pa.set_defaults(fn=cmd_add_app)
    pc = sub.add_parser("corrections", help="list graph corrections made by notes, or revert one")
    pc.add_argument("--revert", metavar="ID")
    pc.add_argument("--set-owner", metavar="NAME", help="create the owner node if there is none yet")
    pc.set_defaults(fn=cmd_corrections)
    pcap = sub.add_parser("capture").add_subparsers(dest="capture_cmd", required=True)
    pd = pcap.add_parser("add-device", help="create a token for POST /api/capture (e.g. an iOS Shortcut)")
    pd.add_argument("device")
    pd.set_defaults(fn=cmd_add_device)
    pdg = sub.add_parser("digest", help="build weekly digests that are due")
    pdg.add_argument("--now", action="store_true", help="also build the current, unfinished week")
    pdg.set_defaults(fn=cmd_digest)
    sub.add_parser("policy", help="show the ingest policy in effect").set_defaults(fn=cmd_policy)
    pe = sub.add_parser("export")
    pe.add_argument("--format", default="nquads", choices=["nquads", "trig", "turtle", "json-ld"])
    pe.set_defaults(fn=cmd_export)
    sub.add_parser("status").set_defaults(fn=cmd_status)
    args = p.parse_args(argv)
    s = Settings.from_env()
    set_iri_base(s.iri_base)
    return args.fn(s, args)


if __name__ == "__main__":
    raise SystemExit(main())
