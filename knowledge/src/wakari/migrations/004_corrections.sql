-- Changes to the graph stated in notes ("X and Y are the same person", "my name is …").
-- Each row records exactly which quads it removed and added, so it can be reverted.
CREATE TABLE IF NOT EXISTS corrections (
  id           text PRIMARY KEY,
  document_id  text REFERENCES documents(id) ON DELETE SET NULL,
  action       text NOT NULL,
  args         jsonb NOT NULL DEFAULT '{}',
  dedupe_key   text NOT NULL UNIQUE,
  graph        text,
  removed      jsonb NOT NULL DEFAULT '[]',
  added        jsonb NOT NULL DEFAULT '[]',
  summary      text NOT NULL DEFAULT '',
  applied_at   timestamptz NOT NULL DEFAULT now(),
  reverted_at  timestamptz
);
CREATE INDEX IF NOT EXISTS corrections_doc ON corrections (document_id);
