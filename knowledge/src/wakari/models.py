"""The model layer: one interface over local models (Ollama) and Claude.

- Embeddings: Ollama (default, local) or a deterministic hashing embedder (no model needed; for
  tests and for running without Ollama). Claude has no embeddings endpoint, so embeddings stay local.
- Chat (extraction and answers): Ollama or Claude, chosen per task in settings.

Sensitivity routing: anything marked `private` is never sent to Claude. `for_sensitivity()`
returns a local model (or None) in that case.
"""

from __future__ import annotations

import hashlib
import json
import logging
import math
import re
from dataclasses import dataclass
from typing import Any, Protocol

import httpx

from .config import Settings

log = logging.getLogger(__name__)


class Embedder(Protocol):
    name: str

    async def embed(self, texts: list[str], *, query: bool = False) -> list[list[float]]: ...


class ChatModel(Protocol):
    name: str
    local: bool

    async def complete(self, system: str, prompt: str, *, json_schema: dict | None = None, max_tokens: int = 4000) -> str: ...


# -- embeddings ---------------------------------------------------------------------------------


class HashEmbedder:
    """Bag-of-words feature hashing. Crude, but deterministic and dependency-free."""

    def __init__(self, dim: int = 256):
        self.dim = dim
        self.name = f"hash-{dim}"

    async def embed(self, texts: list[str], *, query: bool = False) -> list[list[float]]:
        out = []
        for t in texts:
            v = [0.0] * self.dim
            for w in re.findall(r"[a-z0-9]+", t.lower()):
                h = int.from_bytes(hashlib.blake2b(w.encode(), digest_size=8).digest(), "big")
                v[h % self.dim] += 1.0 if (h >> 63) else -1.0
            n = math.sqrt(sum(x * x for x in v)) or 1.0
            out.append([x / n for x in v])
        return out


class OllamaEmbedder:
    # nomic-embed-text expects task prefixes; other models ignore them harmlessly.
    PREFIXES = {"nomic-embed-text": ("search_document: ", "search_query: ")}

    def __init__(self, url: str, model: str):
        self.url = url.rstrip("/")
        self.model = model
        self.name = model

    async def embed(self, texts: list[str], *, query: bool = False) -> list[list[float]]:
        base = self.model.split(":")[0]
        doc_p, q_p = self.PREFIXES.get(base, ("", ""))
        prefix = q_p if query else doc_p
        async with httpx.AsyncClient(timeout=300) as client:
            r = await client.post(
                f"{self.url}/api/embed",
                json={"model": self.model, "input": [prefix + t for t in texts]},
            )
            r.raise_for_status()
            return r.json()["embeddings"]


# -- chat ---------------------------------------------------------------------------------------


class OllamaChat:
    local = True

    def __init__(self, url: str, model: str, num_ctx: int = 4096):
        self.url = url.rstrip("/")
        self.model = model
        self.num_ctx = num_ctx
        self.name = f"ollama:{model}"

    async def complete(self, system: str, prompt: str, *, json_schema: dict | None = None, max_tokens: int = 4000) -> str:
        return (await self.complete_with_usage(system, prompt, json_schema=json_schema, max_tokens=max_tokens))[0]

    async def complete_with_usage(self, system: str, prompt: str, *, json_schema: dict | None = None,
                                  max_tokens: int = 4000) -> tuple[str, dict[str, Any]]:
        body: dict[str, Any] = {
            "model": self.model,
            "stream": False,
            "messages": [{"role": "system", "content": system}, {"role": "user", "content": prompt}],
            "options": {"temperature": 0.1, "num_predict": max_tokens, "num_ctx": self.num_ctx},
        }
        if json_schema is not None:
            body["format"] = json_schema
        async with httpx.AsyncClient(timeout=600) as client:
            r = await client.post(f"{self.url}/api/chat", json=body)
            r.raise_for_status()
            data = r.json()
            usage = {"input_tokens": data.get("prompt_eval_count"), "output_tokens": data.get("eval_count"),
                     "model": self.model}
            return data["message"]["content"], usage


class ClaudeChat:
    local = False

    def __init__(self, api_key: str | None, model: str):
        import anthropic

        self._client = anthropic.AsyncAnthropic(api_key=api_key) if api_key else anthropic.AsyncAnthropic()
        self.model = model
        self.name = f"claude:{model}"

    async def complete(self, system: str, prompt: str, *, json_schema: dict | None = None, max_tokens: int = 4000) -> str:
        return (await self.complete_with_usage(system, prompt, json_schema=json_schema, max_tokens=max_tokens))[0]

    async def complete_with_usage(self, system: str, prompt: str, *, json_schema: dict | None = None,
                                  max_tokens: int = 4000) -> tuple[str, dict[str, Any]]:
        output_config: dict[str, Any] = {"effort": "low"}
        if json_schema is not None:
            output_config["format"] = {"type": "json_schema", "schema": json_schema}
        resp = await self._client.beta.messages.create(
            model=self.model,
            max_tokens=max(max_tokens, 16000),
            system=system,
            messages=[{"role": "user", "content": prompt}],
            output_config=output_config,
            betas=["server-side-fallback-2026-07-01"],
            fallbacks="default",
        )
        if resp.stop_reason == "refusal":
            raise RuntimeError("Claude declined this request")
        usage = {"input_tokens": resp.usage.input_tokens, "output_tokens": resp.usage.output_tokens,
                 "model": resp.model, "stop_reason": resp.stop_reason}
        return "".join(b.text for b in resp.content if b.type == "text"), usage


@dataclass
class Models:
    embedder: Embedder
    chat: ChatModel | None
    extractor: ChatModel | None
    local_chat: ChatModel | None  # used for private content when `chat` is not local

    def chat_for(self, sensitivity: str) -> ChatModel | None:
        return _route(self.chat, self.local_chat, sensitivity)

    def extractor_for(self, sensitivity: str) -> ChatModel | None:
        return _route(self.extractor, self.local_chat, sensitivity)


def _route(preferred: ChatModel | None, local: ChatModel | None, sensitivity: str) -> ChatModel | None:
    if preferred is None:
        return None
    if sensitivity == "private" and not preferred.local:
        return local
    return preferred


def _chat(provider: str, model: str, s: Settings) -> ChatModel | None:
    provider = provider.lower()
    if provider in {"none", "off", ""}:
        return None
    if provider == "ollama":
        return OllamaChat(s.ollama_url, model, s.ollama_num_ctx)
    if provider in {"claude", "anthropic"}:
        return ClaudeChat(s.anthropic_api_key, model)
    raise ValueError(f"unknown chat provider {provider!r}")


def build(s: Settings) -> Models:
    if s.embed_provider == "hash":
        embedder: Embedder = HashEmbedder()
    elif s.embed_provider == "ollama":
        embedder = OllamaEmbedder(s.ollama_url, s.embed_model)
    else:
        raise ValueError(f"unknown embedding provider {s.embed_provider!r}")
    chat_model = s.claude_model if s.chat_provider in {"claude", "anthropic"} else s.chat_model
    chat = _chat(s.chat_provider, chat_model, s)
    extractor = _chat(s.effective_extract_provider, s.effective_extract_model, s)
    # A local fallback for private content exists only when Ollama is configured for something.
    local = None
    if s.chat_provider == "ollama" or s.effective_extract_provider == "ollama" or s.embed_provider == "ollama":
        local = OllamaChat(s.ollama_url, s.chat_model if s.chat_provider == "ollama" else "llama3.2:3b", s.ollama_num_ctx)
    return Models(embedder=embedder, chat=chat, extractor=extractor, local_chat=local)


async def ollama_ensure(s: Settings, models: list[str]) -> None:
    """Pull any missing Ollama models (first run of a fresh install)."""
    async with httpx.AsyncClient(timeout=None) as client:
        r = await client.get(f"{s.ollama_url.rstrip('/')}/api/tags")
        r.raise_for_status()
        have = {m["name"] for m in r.json().get("models", [])}
        have |= {n.removesuffix(":latest") for n in have}
        for m in dict.fromkeys(models):
            if m in have or f"{m}:latest" in have:
                continue
            log.info("pulling Ollama model %s (first run only)", m)
            async with client.stream("POST", f"{s.ollama_url.rstrip('/')}/api/pull", json={"model": m}) as resp:
                resp.raise_for_status()
                last = ""
                async for line in resp.aiter_lines():
                    try:
                        status = json.loads(line).get("status", "")
                    except ValueError:
                        continue
                    if status != last and not status.startswith("pulling "):
                        log.info("  %s: %s", m, status)
                    last = status
