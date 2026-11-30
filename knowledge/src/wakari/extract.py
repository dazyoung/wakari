"""Topic and entity extraction with a chat model (knowledge-store.md §6 step 4).

The model proposes; this module validates and normalises. Nothing the model returns is trusted
as an IRI or a predicate: it only supplies names, which the graph writer resolves to nodes.
"""

from __future__ import annotations

import json
import logging
import re
from dataclasses import dataclass, field

from .models import ChatModel

log = logging.getLogger(__name__)

EXTRACTOR_VERSION = "llm-entities/1"
CLOUD_MAX_CHARS = 400_000

SCHEMA = {
    "type": "object",
    "properties": {
        "topics": {"type": "array", "items": {"type": "string"}},
        "people": {
            "type": "array",
            "items": {
                "type": "object",
                "properties": {"name": {"type": "string"}, "about": {"type": "string"}},
                "required": ["name", "about"],
                "additionalProperties": False,
            },
        },
        "organizations": {"type": "array", "items": {"type": "string"}},
        "places": {"type": "array", "items": {"type": "string"}},
    },
    "required": ["topics", "people", "organizations", "places"],
    "additionalProperties": False,
}

SYSTEM = """You file notes in a personal knowledge base. Read the note and return JSON with:
- topics: 1 to 4 short topic labels (1-3 words, Title Case) the note is about. Prefer labels from the
  existing list when they fit; propose a new one only when none fits. Topics are subjects, not the
  kind of note (never "Dictation", "Note" or "Meeting").
- people: real people named in the note (not "I", "me", "we", "you", the author, or generic roles
  like "the plumber"). Give each the name as written and a few words on who they are or why they
  are mentioned.
- organizations: companies, teams or institutions named in the note.
- places: named places (cities, venues, addresses).
Only include what the note actually says. Return empty lists when there is nothing. Output JSON only."""


@dataclass
class Person:
    name: str
    about: str = ""


@dataclass
class Extraction:
    topics: list[str] = field(default_factory=list)
    people: list[Person] = field(default_factory=list)
    organizations: list[str] = field(default_factory=list)
    places: list[str] = field(default_factory=list)
    model: str | None = None


# Labels that describe the kind of capture, not what it's about.
_NOT_TOPICS = {"dictation", "dictations", "note", "notes", "meeting", "meetings", "recording", "recordings",
               "transcript", "transcription", "voice memo", "voice note", "capture", "untitled"}
_NOT_PEOPLE = {"i", "me", "we", "you", "us", "myself", "author", "the author", "user", "the user", "speaker", "narrator"}


def _clean(s: object, max_len: int = 80) -> str:
    text = re.sub(r"\s+", " ", str(s or "")).strip().strip(".,;:")
    return text[:max_len]


def _dedupe(items: list[str]) -> list[str]:
    seen: set[str] = set()
    out = []
    for i in items:
        k = i.casefold()
        if i and k not in seen:
            seen.add(k)
            out.append(i)
    return out


def parse(raw: str) -> Extraction:
    m = re.search(r"\{.*\}", raw, re.S)
    if not m:
        return Extraction()
    try:
        data = json.loads(m.group(0))
    except ValueError:
        return Extraction()
    if not isinstance(data, dict):
        return Extraction()

    def strings(key: str, limit: int) -> list[str]:
        v = data.get(key) or []
        if not isinstance(v, list):
            return []
        return _dedupe([_clean(x, 60) for x in v if isinstance(x, (str, int, float))])[:limit]

    people: list[Person] = []
    seen: set[str] = set()
    for p in data.get("people") or []:
        if isinstance(p, str):
            p = {"name": p}
        if not isinstance(p, dict):
            continue
        name = _clean(p.get("name"), 80)
        if not name or name.casefold() in _NOT_PEOPLE or name.casefold() in seen:
            continue
        if not re.search(r"[A-Za-z]", name):
            continue
        seen.add(name.casefold())
        people.append(Person(name=name, about=_clean(p.get("about"), 200)))
    topics = [t[:1].upper() + t[1:] for t in strings("topics", 6) if t.casefold() not in _NOT_TOPICS][:4]
    return Extraction(
        topics=topics,
        people=people[:20],
        organizations=strings("organizations", 10),
        places=strings("places", 10),
    )


def _appears(name: str, text_words: set[str]) -> bool:
    words = [w for w in re.findall(r"\w+", name.casefold()) if len(w) >= 3 or w.isdigit()]
    return bool(words) and any(w in text_words for w in words)


def grounded(ex: Extraction, text: str) -> Extraction:
    """Drop people, organisations and places whose names don't occur in the text at all.
    Small local models sometimes invent a plausible name ("John Doe"); this is a cheap check."""
    words = set(re.findall(r"\w+", text.casefold()))
    ex.people = [p for p in ex.people if _appears(p.name, words)]
    ex.organizations = [o for o in ex.organizations if _appears(o, words)]
    ex.places = [p for p in ex.places if _appears(p, words)]
    return ex


async def extract(model: ChatModel, title: str, text: str, existing_topics: list[str]) -> Extraction:
    # Local models have a small context window; leave room for the prompt and the answer.
    limit = int(getattr(model, "num_ctx", 0) * 2.5) or CLOUD_MAX_CHARS
    body = text if len(text) <= limit else text[:limit] + "\n…"
    topics = ", ".join(existing_topics[:200]) or "(none yet)"
    prompt = f"Existing topics: {topics}\n\nNote title: {title}\n\n<note>\n{body}\n</note>"
    raw = await model.complete(SYSTEM, prompt, json_schema=SCHEMA, max_tokens=1500)
    result = grounded(parse(raw), f"{title}\n{body}")
    result.model = model.name
    return result
