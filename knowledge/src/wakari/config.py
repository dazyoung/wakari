"""Settings, read from environment variables (and optionally a .env-style file).

Nothing machine-specific is hardcoded: hosts, ports, paths and keys all come from here.
"""

from __future__ import annotations

import os
from dataclasses import dataclass, field
from pathlib import Path


def _env(name: str, default: str | None = None) -> str | None:
    value = os.environ.get(name)
    if value is None or value == "":
        file_var = os.environ.get(name + "_FILE")
        if file_var:
            return Path(file_var).read_text().strip()
        return default
    return value


def _int(name: str, default: int) -> int:
    return int(_env(name, str(default)))  # type: ignore[arg-type]


def _bool(name: str, default: bool) -> bool:
    v = _env(name)
    if v is None:
        return default
    return v.strip().lower() in {"1", "true", "yes", "on"}


def normalise_base_path(p: str | None) -> str:
    p = (p or "").strip()
    if not p or p == "/":
        return ""
    return "/" + p.strip("/")


@dataclass
class Settings:
    database_url: str = "postgresql://wakari:wakari@127.0.0.1:5432/wakari"
    nats_url: str = "nats://127.0.0.1:4222"
    nats_user: str | None = None
    nats_password: str | None = None
    nats_monitor_url: str | None = None

    inbox_dir: Path | None = None
    inbox_poll_seconds: int = 10
    inbox_settle_seconds: int = 45
    blob_dir: Path | None = None
    capture_inbox_dir: Path | None = None
    capture_tokens: dict[str, str] = field(default_factory=dict)  # device -> sha256(token)

    # Model layer
    embed_provider: str = "ollama"  # ollama | hash
    embed_model: str = "nomic-embed-text"
    chat_provider: str = "ollama"  # ollama | claude | none
    chat_model: str = "llama3.2:3b"
    extract_provider: str | None = None  # defaults to chat_provider
    extract_model: str | None = None
    ollama_url: str = "http://127.0.0.1:11434"
    ollama_pull: bool = True
    ollama_num_ctx: int = 4096
    anthropic_api_key: str | None = None
    claude_model: str = "claude-opus-5-5"

    chunk_tokens: int = 500
    chunk_overlap: int = 50
    workers: int = 1

    iri_base: str = "urn:wakari:"
    owner_name: str | None = None
    config_dir: Path | None = None
    timezone: str = "UTC"

    # Gateway
    gateway_host: str = "127.0.0.1"
    gateway_port: int = 7480
    gateway_tokens: dict[str, str] = field(default_factory=dict)  # app-id -> sha256(token)

    # Web explorer
    web_host: str = "127.0.0.1"
    web_port: int = 8476
    web_base_path: str = ""
    web_title: str = "Wakari"

    @classmethod
    def from_env(cls) -> "Settings":
        s = cls()
        s.database_url = _env("WAKARI_DATABASE_URL", s.database_url)  # type: ignore[assignment]
        s.nats_url = _env("WAKARI_NATS_URL", s.nats_url)  # type: ignore[assignment]
        s.nats_user = _env("WAKARI_NATS_USER")
        s.nats_password = _env("WAKARI_NATS_PASSWORD")
        s.nats_monitor_url = _env("WAKARI_NATS_MONITOR_URL")
        inbox = _env("WAKARI_INBOX_DIR")
        s.inbox_dir = Path(inbox).expanduser() if inbox else None
        s.inbox_poll_seconds = _int("WAKARI_INBOX_POLL_SECONDS", s.inbox_poll_seconds)
        s.inbox_settle_seconds = _int("WAKARI_INBOX_SETTLE_SECONDS", s.inbox_settle_seconds)
        blobs = _env("WAKARI_BLOB_DIR")
        s.blob_dir = Path(blobs).expanduser() if blobs else None
        cap = _env("WAKARI_CAPTURE_INBOX_DIR")
        s.capture_inbox_dir = Path(cap).expanduser() if cap else None
        s.capture_tokens = parse_tokens(_env("WAKARI_CAPTURE_TOKENS", "") or "")

        s.embed_provider = _env("WAKARI_EMBED_PROVIDER", s.embed_provider)  # type: ignore[assignment]
        s.embed_model = _env("WAKARI_EMBED_MODEL", s.embed_model)  # type: ignore[assignment]
        s.chat_provider = _env("WAKARI_CHAT_PROVIDER", s.chat_provider)  # type: ignore[assignment]
        s.chat_model = _env("WAKARI_CHAT_MODEL", s.chat_model)  # type: ignore[assignment]
        s.extract_provider = _env("WAKARI_EXTRACT_PROVIDER")
        s.extract_model = _env("WAKARI_EXTRACT_MODEL")
        s.ollama_url = _env("WAKARI_OLLAMA_URL", s.ollama_url)  # type: ignore[assignment]
        s.ollama_pull = _bool("WAKARI_OLLAMA_PULL", s.ollama_pull)
        s.ollama_num_ctx = _int("WAKARI_OLLAMA_NUM_CTX", s.ollama_num_ctx)
        s.anthropic_api_key = _env("ANTHROPIC_API_KEY")
        s.claude_model = _env("WAKARI_CLAUDE_MODEL", s.claude_model)  # type: ignore[assignment]

        s.chunk_tokens = _int("WAKARI_CHUNK_TOKENS", s.chunk_tokens)
        s.chunk_overlap = _int("WAKARI_CHUNK_OVERLAP", s.chunk_overlap)
        s.workers = _int("WAKARI_WORKERS", s.workers)
        s.iri_base = _env("WAKARI_IRI_BASE", s.iri_base)  # type: ignore[assignment]
        s.owner_name = _env("WAKARI_OWNER_NAME")
        cfg = _env("WAKARI_CONFIG_DIR")
        s.config_dir = Path(cfg).expanduser() if cfg else None
        s.timezone = _env("WAKARI_TIMEZONE", s.timezone)  # type: ignore[assignment]

        s.gateway_host = _env("WAKARI_GATEWAY_HOST", s.gateway_host)  # type: ignore[assignment]
        s.gateway_port = _int("WAKARI_GATEWAY_PORT", s.gateway_port)
        s.gateway_tokens = parse_tokens(_env("WAKARI_GATEWAY_TOKENS", "") or "")

        s.web_host = _env("WAKARI_WEB_HOST", s.web_host)  # type: ignore[assignment]
        s.web_port = _int("WAKARI_WEB_PORT", s.web_port)
        s.web_base_path = normalise_base_path(_env("WAKARI_WEB_BASE_PATH", ""))
        s.web_title = _env("WAKARI_WEB_TITLE", s.web_title)  # type: ignore[assignment]
        return s

    @property
    def effective_extract_provider(self) -> str:
        return self.extract_provider or self.chat_provider

    @property
    def effective_extract_model(self) -> str:
        if self.extract_model:
            return self.extract_model
        if self.effective_extract_provider == "claude":
            return self.claude_model
        return self.chat_model


def parse_tokens(raw: str) -> dict[str, str]:
    """`app-id:sha256hex` pairs separated by commas or newlines."""
    out: dict[str, str] = {}
    for part in raw.replace("\n", ",").split(","):
        part = part.strip()
        if not part or part.startswith("#"):
            continue
        app, _, digest = part.partition(":")
        if app and digest:
            out[app.strip()] = digest.strip().lower()
    return out
