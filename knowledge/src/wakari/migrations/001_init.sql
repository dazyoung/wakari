-- Wakari knowledge store, first schema. See docs/design/knowledge-store.md §5.
CREATE EXTENSION IF NOT EXISTS vector;

-- Raw events from the bus. Append-only. The system of record.
CREATE TABLE IF NOT EXISTS events (
  pk          bigserial PRIMARY KEY,
  source      text NOT NULL,
  id          text NOT NULL,
  type        text NOT NULL,
  time        timestamptz,
  received_at timestamptz NOT NULL DEFAULT now(),
  envelope    jsonb NOT NULL,
  UNIQUE (source, id)
);

-- Work queue for the processing workers (event-bus.md §7.2).
CREATE TABLE IF NOT EXISTS jobs (
  id          bigserial PRIMARY KEY,
  event_pk    bigint NOT NULL REFERENCES events(pk),
  kind        text NOT NULL DEFAULT 'process',
  status      text NOT NULL DEFAULT 'queued',     -- queued | running | done | failed
  attempts    int  NOT NULL DEFAULT 0,
  run_after   timestamptz NOT NULL DEFAULT now(),
  last_error  text,
  created_at  timestamptz NOT NULL DEFAULT now(),
  updated_at  timestamptz NOT NULL DEFAULT now()
);
CREATE INDEX IF NOT EXISTS jobs_queue ON jobs (status, run_after) WHERE status IN ('queued', 'running');

CREATE TABLE IF NOT EXISTS dead_letters (
  id          bigserial PRIMARY KEY,
  received_at timestamptz NOT NULL DEFAULT now(),
  subject     text,
  payload     text NOT NULL,
  error       text NOT NULL
);

-- One row per ingested item.
CREATE TABLE IF NOT EXISTS documents (
  id           text PRIMARY KEY,            -- ULID, IRI urn:wakari:doc:<id>
  source_key   text NOT NULL UNIQUE,        -- stable identity of the thing, e.g. capture:<uuid>
  event_pk     bigint REFERENCES events(pk),
  kind         text NOT NULL,               -- capture | observation | …
  title        text,
  body         text NOT NULL DEFAULT '',    -- the indexed text
  content_uri  text,
  sensitivity  text NOT NULL DEFAULT 'personal',
  created_at   timestamptz,
  ingested_at  timestamptz NOT NULL DEFAULT now(),
  metadata     jsonb NOT NULL DEFAULT '{}'
);
CREATE INDEX IF NOT EXISTS documents_created ON documents (created_at DESC);

CREATE TABLE IF NOT EXISTS chunks (
  id           text PRIMARY KEY,            -- ULID, IRI urn:wakari:chunk:<id>
  document_id  text NOT NULL REFERENCES documents(id) ON DELETE CASCADE,
  position     int  NOT NULL,
  text         text NOT NULL,
  sensitivity  text NOT NULL,
  tsv          tsvector GENERATED ALWAYS AS (to_tsvector('simple', text)) STORED
);
CREATE INDEX IF NOT EXISTS chunks_tsv ON chunks USING gin (tsv);
CREATE INDEX IF NOT EXISTS chunks_doc ON chunks (document_id, position);

-- Embeddings are per model, so switching models doesn't overwrite the old vectors.
-- One HNSW index per model is created on first use (it needs the dimension).
CREATE TABLE IF NOT EXISTS chunk_embeddings (
  chunk_id   text NOT NULL REFERENCES chunks(id) ON DELETE CASCADE,
  model      text NOT NULL,
  embedding  vector NOT NULL,
  PRIMARY KEY (chunk_id, model)
);

-- RDF quads, owned by wakari.rdfstore.PostgresStore. Terms are stored in N-Triples form.
CREATE TABLE IF NOT EXISTS quads (
  s      text NOT NULL,
  p      text NOT NULL,
  o      text NOT NULL,
  g      text NOT NULL,
  o_md5  uuid GENERATED ALWAYS AS (md5(o)::uuid) STORED,
  PRIMARY KEY (g, s, p, o_md5)
);
CREATE INDEX IF NOT EXISTS quads_sp  ON quads (s, p);
CREATE INDEX IF NOT EXISTS quads_po  ON quads (p, o_md5);
CREATE INDEX IF NOT EXISTS quads_o   ON quads (o_md5);

-- What the inbox watcher has already published, so restarts don't re-send.
CREATE TABLE IF NOT EXISTS inbox_files (
  path         text PRIMARY KEY,
  sha256       text NOT NULL,
  published_at timestamptz NOT NULL DEFAULT now()
);
