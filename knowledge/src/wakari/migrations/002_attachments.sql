-- Files attached to a document (e.g. screenshots and files in a Capture note's .assets folder).
CREATE TABLE IF NOT EXISTS attachments (
  id            text PRIMARY KEY,               -- ULID, IRI urn:wakari:attachment:<id>
  document_id   text NOT NULL REFERENCES documents(id) ON DELETE CASCADE,
  position      int  NOT NULL,
  name          text NOT NULL,                  -- file name
  source_path   text,                           -- where it was found, relative to the inbox
  sha256        text,
  bytes         bigint,
  mediatype     text,
  blob_path     text,                           -- relative to WAKARI_BLOB_DIR, when copied
  text          text NOT NULL DEFAULT '',       -- extracted text (PDF, Word, text, OCR)
  extract_method text,                          -- pdf | docx | text | ocr | none
  error         text
);
CREATE INDEX IF NOT EXISTS attachments_doc ON attachments (document_id, position);

ALTER TABLE chunks ADD COLUMN IF NOT EXISTS attachment_id text REFERENCES attachments(id) ON DELETE CASCADE;
