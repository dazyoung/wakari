"""Topic, entity, relationship and correction extraction with a chat model (knowledge-store.md §6).

The model proposes; this module validates and normalises. Nothing the model returns is trusted
as an IRI or a predicate: it supplies names, keys of entities we showed it, relation names from a
fixed list, and correction actions from a fixed list. The graph writer resolves the rest.

The extractor is graph-aware: it is shown the people, organisations and places already known
(with aliases and a short description, each under a short key like P3), and who the owner of the
knowledge base is, so "my wife", "Christina" and "I" can resolve to existing nodes.
"""

from __future__ import annotations

import json
import logging
import re
from dataclasses import dataclass, field

from .models import ChatModel

log = logging.getLogger(__name__)

EXTRACTOR_VERSION = "llm-entities/2"
CLOUD_MAX_CHARS = 400_000
OWNER = "OWNER"

# relation name -> (predicate as prefix:local, symmetric?)
RELATIONS: dict[str, tuple[str, bool]] = {
    "spouse": ("schema:spouse", True),
    "partner": ("wk:partner", True),
    "parent_of": ("schema:children", False),
    "child_of": ("schema:parent", False),
    "sibling": ("schema:sibling", True),
    "relative": ("schema:relatedTo", True),
    "friend": ("wk:friend", True),
    "colleague": ("schema:colleague", True),
    "knows": ("foaf:knows", True),
    "works_for": ("schema:worksFor", False),
    "member_of": ("schema:memberOf", False),
    "studies_at": ("wk:studiesAt", False),
    "lives_in": ("schema:homeLocation", False),
    "lived_in": ("wk:livedIn", False),
    "born_in": ("schema:birthPlace", False),
    "located_in": ("schema:containedInPlace", False),
    "reading": ("wk:reads", False),
    "finished": ("wk:finished", False),
    "watching": ("wk:watches", False),
    "playing": ("wk:plays", False),
    "interested_in": ("wk:interestedIn", False),
    "created": ("schema:creator", False),
}
ACTIONS = ["same_as", "not_same", "rename", "alias", "retype", "retract_relation", "owner_is"]
ENTITY_TYPES = ["person", "organization", "place", "work"]

_ENTITY = {
    "type": "object",
    "properties": {
        "name": {"type": "string"},
        "existing": {"type": "string"},
        "about": {"type": "string"},
    },
    "required": ["name", "existing", "about"],
    "additionalProperties": False,
}

SCHEMA = {
    "type": "object",
    "properties": {
        "topics": {"type": "array", "items": {"type": "string"}},
        "people": {"type": "array", "items": _ENTITY},
        "organizations": {"type": "array", "items": _ENTITY},
        "places": {"type": "array", "items": _ENTITY},
        "works": {"type": "array", "items": _ENTITY},
        "relations": {
            "type": "array",
            "items": {
                "type": "object",
                "properties": {
                    "subject": {"type": "string"},
                    "relation": {"type": "string", "enum": list(RELATIONS)},
                    "object": {"type": "string"},
                },
                "required": ["subject", "relation", "object"],
                "additionalProperties": False,
            },
        },
        "corrections": {
            "type": "array",
            "items": {
                "type": "object",
                "properties": {
                    "action": {"type": "string", "enum": ACTIONS},
                    "entity": {"type": "string"},
                    "other": {"type": "string"},
                    "value": {"type": "string"},
                },
                "required": ["action", "entity", "other", "value"],
                "additionalProperties": False,
            },
        },
    },
    "required": ["topics", "people", "organizations", "places", "works", "relations", "corrections"],
    "additionalProperties": False,
}

SYSTEM = """You maintain a personal knowledge graph from the owner's notes. Most notes are the owner
talking ("I", "me", "my"), so first-person words refer to the owner, written OWNER. Read the note and
return JSON with:

- topics: 1 to 4 short topic labels (1-3 words, Title Case) the note is about. Prefer existing topics
  when they fit. Topics are subjects, never the kind of note ("Dictation", "Note", "Meeting").
- people, organizations, places, works: real ones the note talks about (works = books, manga and
  comic series, films, TV shows, games, albums, courses). For each give the name as written,
  "existing": the key (like P3) of the known entity it refers to, or "" if it is new, and "about":
  a few words on who or what it is. Match to a known entity when the note clearly means the same one,
  even with a different spelling or transcription (for example a known "Kristina", the owner's wife,
  written "Christina" in a note about the owner's wife). Never list the owner as a person. Never list
  generic roles ("the speaker", "the plumber", "my parents" without names). Never list words from
  study material, examples or vocabulary lists (such as foreign words on a homework sheet).
- relations: facts the note states between entities or the owner, using only these relations:
  {relations}. subject and object are OWNER, a key, or a name from your lists above.
  Example: "I'm married to Kristina" gives subject OWNER, relation spouse, object Kristina.
  Events from the owner's apps record the owner's own activity: "Read ch. 1-4 of X" gives OWNER
  reading X; "Added X to the manga library" gives OWNER interested_in X; "Finished X" gives OWNER
  finished X.
- corrections: ONLY when the note explicitly corrects or clarifies the knowledge base itself, e.g.
  "Christina and Kristina are the same person", "it's spelled Kristina", "Acme is a place, not a
  company", "I don't work for Acme any more", "my name is Sam Lee". Actions:
  same_as (entity and other are one; entity is the correct one), not_same (undo a wrong merge),
  rename (entity's correct name is value), alias (value is another name for entity),
  retype (entity is really a value: person, organization, place or work),
  retract_relation (the relation named in value between entity and other is wrong or has ended),
  owner_is (the owner's name is value; use it whenever the owner states their own name).
  entity and other are OWNER, keys or names; use "" when not needed. Do not turn ordinary new facts
  into corrections.

Only include what the note says. Use empty lists when there is nothing. Output JSON only."""


@dataclass
class Entity:
    name: str
    existing: str = ""
    about: str = ""


Person = Entity  # kept for older callers


@dataclass
class Relation:
    subject: str
    relation: str
    object: str


@dataclass
class Correction:
    action: str
    entity: str = ""
    other: str = ""
    value: str = ""


@dataclass
class Extraction:
    topics: list[str] = field(default_factory=list)
    people: list[Entity] = field(default_factory=list)
    organizations: list[Entity] = field(default_factory=list)
    places: list[Entity] = field(default_factory=list)
    works: list[Entity] = field(default_factory=list)
    relations: list[Relation] = field(default_factory=list)
    corrections: list[Correction] = field(default_factory=list)
    model: str | None = None


# Labels that describe the kind of capture, not what it's about.
_NOT_TOPICS = {"dictation", "dictations", "note", "notes", "meeting", "meetings", "recording", "recordings",
               "transcript", "transcription", "voice memo", "voice note", "capture", "untitled"}
_NOT_PEOPLE = {"i", "me", "we", "you", "us", "myself", "author", "the author", "user", "the user", "speaker",
               "the speaker", "narrator", "the narrator", "owner", "the owner", "speaker's parents",
               "the speaker's parents", "my wife", "my husband", "my parents"}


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


def _entities(v: object, limit: int, people: bool = False) -> list[Entity]:
    out: list[Entity] = []
    seen: set[str] = set()
    for item in v if isinstance(v, list) else []:
        if isinstance(item, (str, int, float)):
            item = {"name": str(item)}
        if not isinstance(item, dict):
            continue
        name = _clean(item.get("name"), 80)
        if not name or not re.search(r"[^\W\d_]", name) or name.casefold() in seen:
            continue
        if people and (name.casefold() in _NOT_PEOPLE or name.upper() == OWNER):
            continue
        seen.add(name.casefold())
        out.append(Entity(name=name, existing=_clean(item.get("existing"), 12), about=_clean(item.get("about"), 200)))
    return out[:limit]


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
    raw_topics = data.get("topics") if isinstance(data.get("topics"), list) else []
    topics = _dedupe([_clean(t, 60) for t in raw_topics if isinstance(t, (str, int, float))])
    topics = [t[:1].upper() + t[1:] for t in topics if t.casefold() not in _NOT_TOPICS][:4]
    rels = []
    for r in data.get("relations") or []:
        if isinstance(r, dict) and r.get("relation") in RELATIONS:
            s, o = _clean(r.get("subject"), 80), _clean(r.get("object"), 80)
            if s and o and s.casefold() != o.casefold():
                rels.append(Relation(s, r["relation"], o))
    corrs = []
    for c in data.get("corrections") or []:
        if isinstance(c, dict) and c.get("action") in ACTIONS:
            corrs.append(Correction(c["action"], _clean(c.get("entity"), 80), _clean(c.get("other"), 80),
                                    _clean(c.get("value"), 80)))
    return Extraction(
        topics=topics,
        people=_entities(data.get("people"), 20, people=True),
        organizations=_entities(data.get("organizations"), 10),
        places=_entities(data.get("places"), 10),
        works=_entities(data.get("works"), 10),
        relations=rels[:30],
        corrections=corrs[:10],
    )


def _appears(name: str, text_words: set[str]) -> bool:
    words = [w for w in re.findall(r"\w+", name.casefold()) if len(w) >= 3 or w.isdigit()]
    return bool(words) and any(w in text_words for w in words)


def grounded(ex: Extraction, text: str) -> Extraction:
    """Drop people, organisations, places and works whose names (as written in the note) don't occur
    in the text at all. Small models sometimes invent a plausible name ("John Doe") or attach a known
    person to a note that never mentions them; this is a cheap check. A match to a known entity under
    a different spelling still passes, because the name as written is in the text."""
    words = set(re.findall(r"\w+", text.casefold()))

    def keep(e: Entity) -> bool:
        return _appears(e.name, words)

    ex.people = [p for p in ex.people if keep(p)]
    ex.organizations = [o for o in ex.organizations if keep(o)]
    ex.places = [p for p in ex.places if keep(p)]
    ex.works = [w for w in ex.works if keep(w)]
    return ex


def describe_known(known: list[dict], owner: str | None) -> str:
    lines = [f"OWNER: {owner}" if owner else "OWNER: (name not known yet)"]
    for k in known:
        extra = f" (also: {', '.join(k['aliases'])})" if k.get("aliases") else ""
        about = f" - {k['about']}" if k.get("about") else ""
        lines.append(f"{k['key']}: {k['type']} {k['name']}{extra}{about}")
    return "\n".join(lines)


async def extract(model: ChatModel, title: str, text: str, existing_topics: list[str],
                  known: list[dict] | None = None, owner: str | None = None, context: str = "") -> Extraction:
    # Local models have a small context window; leave room for the prompt and the answer.
    limit = int(getattr(model, "num_ctx", 0) * 2.5) or CLOUD_MAX_CHARS
    body = text if len(text) <= limit else text[:limit] + "\n…"
    topics = ", ".join(existing_topics[:200]) or "(none yet)"
    system = SYSTEM.format(relations=", ".join(RELATIONS))
    prompt = (f"Known entities:\n{describe_known(known or [], owner)}\n\nExisting topics: {topics}\n\n{context}"
              f"Note title: {title}\n\n<note>\n{body}\n</note>")
    raw = await model.complete(system, prompt, json_schema=SCHEMA, max_tokens=3000)
    result = grounded(parse(raw), f"{title}\n{body}")
    result.model = model.name
    return result
