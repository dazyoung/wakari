-- Ingest policy: the tier each event got at intake, and which digest it rolls into.
ALTER TABLE events ADD COLUMN IF NOT EXISTS tier text;
ALTER TABLE events ADD COLUMN IF NOT EXISTS digest text;
CREATE INDEX IF NOT EXISTS events_digest ON events (digest, time) WHERE tier = 'log';

-- One row per built digest document (app × digest group × ISO week).
CREATE TABLE IF NOT EXISTS digests (
  source_key    text PRIMARY KEY,             -- digest:<app>:<group>:<iso-week>
  app           text NOT NULL,
  digest        text NOT NULL,
  week          text NOT NULL,                -- e.g. 2026-W48
  document_id   text REFERENCES documents(id) ON DELETE SET NULL,
  event_count   int  NOT NULL,
  last_event_pk bigint NOT NULL,
  built_at      timestamptz NOT NULL DEFAULT now()
);
