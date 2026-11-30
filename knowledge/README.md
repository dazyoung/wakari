# Wakari knowledge core

The Python half of Wakari: it ingests captures and events into one Postgres database, then lets you
search, ask questions with cited answers, browse topics and people, and query the graph with SPARQL.

Design: [knowledge store](../docs/design/knowledge-store.md) · [event bus](../docs/design/event-bus.md)

## Install and run (Docker)

From the repository root:

```bash
cp .env.example .env        # optional; set WAKARI_INBOX_DIR to your Capture inbox
docker compose up -d
```

That starts:

| Service | What it is | Reachable at |
|---|---|---|
| `web` | The explorer | `http://127.0.0.1:8476/` (`WAKARI_WEB_PORT`, `WAKARI_WEB_BASE_PATH`) |
| `gateway` | HTTP publishing for other apps (`POST /v1/events`) | `http://127.0.0.1:7480/` (`WAKARI_GATEWAY_PORT`) |
| `core` | Intake, processing workers, inbox watcher | internal |
| `postgres` | Postgres 17 with pgvector | internal |
| `nats` | NATS with JetStream | internal |
| `ollama` | Local models | internal |

The first start downloads two local models (about 2.3 GB): `nomic-embed-text` for embeddings and
`llama3.2:3b` for extraction and answers. Watch progress with `docker compose logs -f core`.

On a Mac, Ollama in a container runs on the CPU. If you already run [Ollama](https://ollama.com)
natively, set `WAKARI_OLLAMA_URL=http://host.docker.internal:11434` and `WAKARI_OLLAMA_REPLICAS=0`
for GPU speed and to skip the bundled one. The container also needs about 3 GB of free memory for
the 3B chat model; if Docker's VM is smaller, use the host Ollama or a smaller `WAKARI_CHAT_MODEL`.

To keep machine-specific settings outside the checkout, put them in any file and pass it:
`docker compose --env-file ~/.config/wakari/wakari.env up -d`.

### Behind a reverse proxy

Set `WAKARI_WEB_BASE_PATH=/wakari` and point the proxy at the explorer. Links are generated under
the base path, and requests are accepted whether or not the proxy strips the prefix.

## Install without Docker

Needs Python 3.12+, a Postgres with the `vector` extension, a NATS server with JetStream, and
optionally Ollama.

```bash
uv tool install ./knowledge          # or: pip install ./knowledge
export WAKARI_DATABASE_URL=postgresql://wakari:...@127.0.0.1:5432/wakari
export WAKARI_NATS_URL=nats://127.0.0.1:4222
export WAKARI_INBOX_DIR=~/Wakari/Inbox
wakari-core &      # intake, workers, inbox watcher (applies migrations on start)
wakari-gateway &   # 127.0.0.1:7480
wakari-web         # 127.0.0.1:8476
```

## Commands

```bash
wakari import ~/Wakari/Inbox --process   # ingest a folder directly, no bus needed
wakari process --all                     # re-process everything (e.g. after changing models)
wakari status                            # counts, queue, recent failures
wakari bus add-app example-fitness       # create a gateway token for an app
wakari export --format nquads > graph.nq # dump the graph
```

In Docker, prefix with `docker compose exec core`, e.g. `docker compose exec core wakari status`.

## Configuration

All settings are environment variables (a `_FILE` suffix reads the value from a file, for secrets).

| Variable | Default | Notes |
|---|---|---|
| `WAKARI_DATABASE_URL` | `postgresql://wakari:wakari@127.0.0.1:5432/wakari` | |
| `WAKARI_NATS_URL` | `nats://127.0.0.1:4222` | Plus `WAKARI_NATS_USER` / `WAKARI_NATS_PASSWORD` if the server uses auth. |
| `WAKARI_INBOX_DIR` | unset (watcher off) | Folder of Capture Markdown files. Read only; files are never changed. |
| `WAKARI_INBOX_POLL_SECONDS` | `10` | |
| `WAKARI_INBOX_SETTLE_SECONDS` | `45` | A file is published once unchanged this long, so Capture's follow-up summary lands in the same event. Later edits are published as `wakari.capture.updated.v1`. |
| `WAKARI_BLOB_DIR` | unset (no copies kept) | Where Wakari keeps its own copy of attachments. `/data/blobs` (a volume) in Docker. |
| `WAKARI_EMBED_PROVIDER` | `ollama` | `ollama`, or `hash` (no model; crude, for testing). |
| `WAKARI_EMBED_MODEL` | `nomic-embed-text` | |
| `WAKARI_CHAT_PROVIDER` | `ollama` | For answers: `ollama`, `claude` or `none`. |
| `WAKARI_CHAT_MODEL` | `llama3.2:3b` | Ollama model for answers. |
| `WAKARI_EXTRACT_PROVIDER` / `_MODEL` | same as chat | For topic and people extraction. |
| `WAKARI_CLAUDE_MODEL` | `claude-opus-5-5` | Used when a provider is `claude`. Needs `ANTHROPIC_API_KEY`. |
| `WAKARI_OLLAMA_URL` | `http://127.0.0.1:11434` | |
| `WAKARI_OLLAMA_NUM_CTX` | `4096` | Context window for local chat models. |
| `WAKARI_CHUNK_TOKENS` / `_OVERLAP` | `500` / `50` | Approximate tokens. |
| `WAKARI_WORKERS` | `1` | Processing workers. |
| `WAKARI_GATEWAY_HOST` / `_PORT` | `127.0.0.1` / `7480` | |
| `WAKARI_GATEWAY_TOKENS` | empty | `app-id:sha256(token)` pairs, comma separated. From `wakari bus add-app`. |
| `WAKARI_WEB_HOST` / `_PORT` | `127.0.0.1` / `8476` | |
| `WAKARI_WEB_BASE_PATH` | empty | e.g. `/wakari`. |
| `WAKARI_IRI_BASE` | `urn:wakari:` | |
| `WAKARI_CONFIG_DIR` | unset | Folder with `ingest.yaml`. In Docker, a host folder mounted at `/config`. |
| `WAKARI_TIMEZONE` | `UTC` | Where weeks start and end for digests, e.g. `Europe/Berlin`. |
| `WAKARI_NATS_MONITOR_URL` | unset | NATS monitoring endpoint (e.g. `http://127.0.0.1:8222`), shown on the System page. |

### Models and privacy

- **Embeddings are always local.** Claude has no embeddings API, so the embedding model runs in Ollama.
- **Answers and extraction** use Ollama by default. Set `WAKARI_CHAT_PROVIDER=claude` (and/or
  `WAKARI_EXTRACT_PROVIDER=claude`) to use Claude; this sends note text to the Anthropic API.
- **Private notes never go to Claude.** Events or captures marked `sensitivity: private` are
  extracted and answered with the local model only; if no local model is configured, they are left
  out of the context sent to Claude and the answer says so.

## What gets stored

- `events`: every envelope received, append-only. Everything else can be rebuilt from it with
  `wakari process --all`.
- `documents`, `chunks`, `chunk_embeddings`: text, chunks and pgvector embeddings (one HNSW index per
  embedding model).
- `quads`: the RDF graph, through a small rdflib `Store` (`wakari.rdfstore`). Each document's facts
  sit in their own named graphs with PROV-O provenance, so re-processing replaces exactly them.
  Shared people, organisations, places and topics live in `urn:wakari:graph:entities`.

### Attachments

Capture saves files and screenshots in a `<note>.assets` folder next to the note and lists them in
the front matter. When a note is ingested:

- The originals are left alone (the inbox is mounted read-only).
- Each file is copied into Wakari's own content-addressed store, `WAKARI_BLOB_DIR/sha256/ab/<sha256>`,
  so the knowledge base keeps it even if the inbox is cleaned out. Postgres holds the metadata and
  the extracted text (table `attachments`), not the bytes.
- Text is extracted locally: PDFs (pypdf), Word `.docx` (python-docx), plain text and Markdown, and
  images through Tesseract OCR (installed in the Docker image; `brew install tesseract` otherwise).
- That text is chunked and embedded with the note, so search hits and answer citations name the
  attachment, and the extractor sees it when picking topics and people.
- In the graph each file is a `schema:MediaObject` (or `schema:ImageObject`) linked from the note
  with `schema:associatedMedia`; chunks from it carry `prov:wasDerivedFrom` the attachment.
- The explorer lists attachments on the note's page and serves Wakari's copy.

### Ingest policy and weekly digests

Each publishing app's events get a tier (`ignore`, `log`, `index`, `extract`; event-bus.md §3.5)
from `ingest.yaml` in `WAKARI_CONFIG_DIR` (or the file named by `WAKARI_INGEST_POLICY`). Rules are
matched top down on the app id and event type (globs); the first match wins, then the defaults:
Wakari's own captures, mail, calendar and files are extracted, anything else is indexed. The file is
re-read when it changes, and `wakari policy` shows what is in effect.

```yaml
- app: example-fitness
  type: "*.record.set.*"       # personal records: into the graph
  tier: extract
- app: example-fitness           # everything else: searchable now, plus a weekly digest
  tier: index
  digest: fitness
  sensitivity: private           # treat as at least private: local models only
  topic: Health
- app: example-home
  tier: ignore
```

Events with a `digest` group (any tier; `log` defaults to the app id) also roll up into one document per app, digest group and ISO week
(`digest:<app>:<group>:<week>`), built once the week ends (in `WAKARI_TIMEZONE`, default UTC) and
rebuilt if late events arrive. It lists each event's `text` by day with its `url` as a link back, and
is indexed (or extracted with `digest_tier: extract`). `wakari digest --now` builds the current week
too. The Bus page shows, per app, how many events landed in each tier.

### You, and correcting the graph by note

Most captures are you talking, so "I", "me" and "my" resolve to an **owner** node. Seed it with
`WAKARI_OWNER_NAME` in your local config (used once, if there is no owner yet), or just say "my name
is …" in a note. Dictations get `schema:author` you, and relationships the note states ("I'm married
to Kristina", "we moved to Germany in 2016") become edges such as `schema:spouse`,
`schema:homeLocation` or `wk:livedIn`, from a fixed list in `wakari/extract.py`.

Extraction is graph-aware: the extractor is shown the people, organisations and places already
known (with aliases), so "Christina" in a note about your wife resolves to the existing "Kristina"
and becomes an alias instead of a new person.

There is no merge button. To reshape the graph, say so in a note:

| Say something like | What happens |
|---|---|
| "Christina and Kristina are the same person" | The two nodes merge; the other name becomes an alias; `owl:sameAs` is recorded. |
| "Christina is not Kristina, they're different people" | Undoes that merge. |
| "It's spelled Kristina" / "Acme is now called Globex" | Rename; the old name becomes an alias. |
| "Kris is short for Kristina" | Adds an alias. |
| "Acme is a place, not a company" | Changes the node's type. |
| "I don't work for Acme any more" | Removes that relationship, and keeps it removed when old notes are re-read. |
| "My name is Sam Lee" | Sets or renames the owner. |

Each change is a user assertion in its own named graph (`wk:assertedBy wk:User`, with
`prov:wasDerivedFrom` the note), so re-extracting notes never undoes it, and it is recorded in the
`corrections` table with exactly what it removed and added. Entity pages show these changes;
`wakari corrections` lists them and `wakari corrections --revert <id>` undoes one. People, places and
organisations that nothing refers to any more are removed when notes are re-processed.

### Capturing from a phone (iOS Shortcut)

`POST /api/capture` on the explorer saves a text note into the inbox as a Capture note
(`source: shortcut`), with a short summary from the chat model, so it goes through the same pipeline
and appears in Capture's History. It needs a per-device token:

```bash
docker compose exec core wakari capture add-device iphone   # prints the token and a config line
```

Put the printed `iphone:<hash>` in `WAKARI_CAPTURE_TOKENS` and restart (`docker compose up -d web`).
The request is JSON (`{"text": "...", "title": "...", "topic": "...", "notes": "..."}`), a form, or
plain text, with `Authorization: Bearer <token>`. Send `Accept: text/plain` for a one-line reply.

A Shortcut that does this: **Dictate Text** → (optional) **Ask for Input** "Topic" →
**Get Contents of URL**: `https://<your host><base path>/api/capture`, Method POST, Headers
`Authorization: Bearer <token>` and `Accept: text/plain`, Request Body JSON with `text` = Dictated
Text and `topic` = Provided Input → **Show Result**. The phone must reach the explorer, e.g. over a
private VPN; don't expose it to the internet.

### System page

`/system` in the explorer shows record counts (items, chunks, embeddings, triples, people, topics,
attachments, events), space used per table and index plus the attachment store, Postgres access
statistics (`pg_stat_database`, `pg_stat_user_tables`), the processing queue, the event bus
(streams and consumer lag, from the NATS monitoring endpoint), and 30 days of activity: items
indexed, events received, and the explorer's own daily counters for searches, questions, SPARQL
queries, page views and attachment downloads (table `activity`; counts only, no query text).

### Event bus monitor

`/bus` is a read-only view of the bus: events per minute, hour and day; stream size, consumer lag,
messages awaiting acknowledgement and redeliveries (from the monitoring endpoint); a live feed
(server-sent events from a plain NATS subscription, so it never affects consumers); and a browser
over either the JetStream buffer or the permanent Postgres record, filtered by NATS subject
pattern, source or payload text. Each event shows its full CloudEvent, whether the core stored it,
its job status or error, and the document it became. Dead letters are listed too.

The explorer connects to NATS with `WAKARI_NATS_URL` (and `WAKARI_NATS_USER`/`_PASSWORD`). With the
per-app auth in `deploy/bus/`, give it a user that may subscribe to `wakari.>` and read
`$JS.API.STREAM.INFO.WAKARI_EVENTS` and `$JS.API.DIRECT.GET.WAKARI_EVENTS.>`.

### Graph view

`/graph` draws the knowledge graph with [Cytoscape.js](https://js.cytoscape.org) (bundled in
`static/vendor/`, no CDN). Notes, people, topics, organisations, places and attachments are
coloured by type, with labelled edges. Click a node for its details, double-click to expand its
neighbours, filter by type or topic, and open any node's page. Note and entity pages link to their
neighbourhood, and SPARQL results can be drawn as a graph: CONSTRUCT results as triples, SELECT
results as `?s ?p ?o` rows or as links from each row's first IRI to its other IRIs.

Topics are SKOS concepts. Eight starter topics are seeded (Work, Home, Family, Holidays, Health,
Finance, Learning, Projects); topics the extractor invents are marked `wk:status "proposed"`.
People are matched to existing ones by exact name (case-insensitive) for now.

## Development

```bash
cd knowledge
uv venv && uv pip install -e '.[dev]'
docker run -d --name wakari-test-pg -e POSTGRES_USER=wakari -e POSTGRES_PASSWORD=test -p 127.0.0.1:55432:5432 pgvector/pgvector:pg17
docker run -d --name wakari-test-nats -p 127.0.0.1:54222:4222 nats:2.11-alpine -js
WAKARI_TEST_DATABASE_URL=postgresql://wakari:test@127.0.0.1:55432/wakari \
WAKARI_TEST_NATS_URL=nats://127.0.0.1:54222 .venv/bin/pytest
```

Tests that need Postgres or NATS are skipped when those variables are unset. Model calls are faked.
