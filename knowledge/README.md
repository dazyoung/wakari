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
