import os
import uuid
from pathlib import Path

import psycopg
import pytest

from wakari import db
from wakari.config import Settings
from wakari.models import HashEmbedder, Models

ADMIN_URL = os.environ.get("WAKARI_TEST_DATABASE_URL")

SAMPLE = """---
wakari_format: 1
id: 2cc820fc-7597-4c15-a852-9a2e1a753250
source: dictation
status: inbox
started: 2026-11-30T12:18:27Z
ended: 2026-11-30T12:18:57Z
duration_seconds: 30
topic: "Pricing idea"
transcription:
  engine: "whisperkit"
  model: "openai_whisper-base.en"
  language: "en"
device: "mac"
capture_app: "wakari-capture/0.1.0"
---

# Pricing idea

## Transcript

We should try usage based pricing for the consulting offer. Priya Shah thought it could work for Acme Ltd.

## Notes

- follow up next week
"""


class FakeChat:
    local = True

    def __init__(self, extraction=None, answer="Usage based pricing [1]."):
        self.name = "fake:chat"
        self.extraction = extraction or {
            "topics": ["Work", "Pricing"],
            "people": [{"name": "Priya Shah", "about": "colleague"}, {"name": "I", "about": "author"}],
            "organizations": ["Acme Ltd"],
            "places": [],
        }
        self.answer = answer
        self.prompts = []

    async def complete(self, system, prompt, *, json_schema=None, max_tokens=4000):
        import json

        self.prompts.append(prompt)
        if json_schema is not None:
            return json.dumps(self.extraction)
        return self.answer


@pytest.fixture
def sample_text():
    return SAMPLE


@pytest.fixture(scope="session")
def database_url():
    if not ADMIN_URL:
        pytest.skip("set WAKARI_TEST_DATABASE_URL to a Postgres with pgvector to run database tests")
    name = "wakari_test_" + uuid.uuid4().hex[:8]
    with psycopg.connect(ADMIN_URL, autocommit=True) as c:
        c.execute(f"CREATE DATABASE {name}")
    url = ADMIN_URL.rsplit("/", 1)[0] + "/" + name
    with db.connect(url) as conn:
        db.migrate(conn)
    yield url
    with psycopg.connect(ADMIN_URL, autocommit=True) as c:
        c.execute(f"DROP DATABASE {name} WITH (FORCE)")


@pytest.fixture
def conn(database_url):
    c = db.connect(database_url)
    c.execute("TRUNCATE events, jobs, dead_letters, documents, chunks, chunk_embeddings, quads, inbox_files RESTART IDENTITY CASCADE")
    c.commit()
    yield c
    c.close()


@pytest.fixture
def settings(database_url, tmp_path):
    s = Settings()
    s.database_url = database_url
    s.inbox_dir = tmp_path / "inbox"
    s.inbox_dir.mkdir()
    s.embed_provider = "hash"
    s.chunk_tokens = 60
    s.chunk_overlap = 10
    return s


@pytest.fixture
def models():
    chat = FakeChat()
    return Models(embedder=HashEmbedder(), chat=chat, extractor=chat, local_chat=chat)
