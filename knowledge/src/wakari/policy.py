"""Ingest policy: what the knowledge core does with each event, per publishing app and event type.

Tiers, from cheapest to most expensive:

- ignore:  dropped at intake (it stays in the bus's own 30-day buffer).
- log:     the envelope is stored in `events`, nothing else; it can feed a weekly digest.
- index:   a document is made from the event's text, chunked and embedded (local), no extraction.
- extract: index, plus topic/people/relationship extraction with the chat model.

Rules come from a YAML file (WAKARI_INGEST_POLICY, or <WAKARI_CONFIG_DIR>/ingest.yaml), matched top
down, first match wins, then the built-in defaults below. A rule:

    - app: example-fitness          # app id glob (from source /apps/<id>); omit for any app
      type: "*.workout.completed.*" # event type glob; omit for any type
      tier: log
      digest: fitness               # also roll into this weekly digest (any tier; log defaults to the app id)
      digest_tier: index            # what the digest document gets (default index)
      sensitivity: private          # a floor: the event is treated as at least this sensitive
      topic: Health                 # a topic hint for documents made from these events

Unknown third-party apps default to `index`, so a new publisher can't spend chat-model calls by
accident; Wakari's own captures, mail and calendar default to `extract`.
"""

from __future__ import annotations

import fnmatch
import logging
import os
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import yaml

log = logging.getLogger(__name__)

TIERS = ("ignore", "log", "index", "extract")
SENSITIVITY_ORDER = {"public": 0, "personal": 1, "private": 2}

DEFAULT_RULES: list[dict[str, Any]] = [
    {"app": "core", "tier": "ignore"},              # the core's own events
    {"app": "capture", "tier": "extract"},          # Wakari Capture and the capture API
    {"type": "wakari.capture.*", "tier": "extract"},
    {"type": "wakari.mail.*", "tier": "extract"},
    {"type": "wakari.calendar.*", "tier": "extract"},
    {"type": "wakari.file.*", "tier": "extract"},
    {"tier": "index"},                              # anything else
]


@dataclass
class Rule:
    tier: str
    app: str | None = None
    type: str | None = None
    digest: str | None = None
    digest_tier: str = "index"
    sensitivity: str | None = None
    topic: str | None = None

    def matches(self, app: str, ev_type: str) -> bool:
        if self.app and not fnmatch.fnmatchcase(app, self.app):
            return False
        if self.type and not fnmatch.fnmatchcase(ev_type, self.type):
            return False
        return True


@dataclass
class Decision:
    tier: str
    sensitivity: str
    digest: str | None = None
    digest_tier: str = "index"
    topic: str | None = None
    rule: str = "default"


@dataclass
class Policy:
    rules: list[Rule] = field(default_factory=list)
    source: str = "defaults"

    def decide(self, ev: dict[str, Any]) -> Decision:
        from .events import app_id_of

        app = app_id_of(ev["source"])
        ev_type = ev["type"]
        sens = ev.get("sensitivity") if ev.get("sensitivity") in SENSITIVITY_ORDER else "personal"
        for i, r in enumerate(self.rules):
            if r.matches(app, ev_type):
                tier = r.tier
                if ev.get("retention") == "ephemeral" and tier in ("index", "extract"):
                    tier = "log"  # the publisher asked for it not to be filed
                if r.sensitivity and SENSITIVITY_ORDER[r.sensitivity] > SENSITIVITY_ORDER[sens]:
                    sens = r.sensitivity
                digest = r.digest or (app if tier == "log" else None)
                return Decision(tier, sens, digest, r.digest_tier, r.topic, rule=f"{self.source}#{i + 1}")
        return Decision("index", sens)


def _rule(raw: Any, where: str) -> Rule:
    if not isinstance(raw, dict):
        raise ValueError(f"{where}: each rule must be a mapping")
    unknown = set(raw) - {"app", "type", "tier", "digest", "digest_tier", "sensitivity", "topic"}
    if unknown:
        raise ValueError(f"{where}: unknown keys {sorted(unknown)}")
    tier = raw.get("tier")
    if tier not in TIERS:
        raise ValueError(f"{where}: tier must be one of {', '.join(TIERS)}")
    if raw.get("digest_tier", "index") not in ("index", "extract"):
        raise ValueError(f"{where}: digest_tier must be index or extract")
    if raw.get("sensitivity") is not None and raw["sensitivity"] not in SENSITIVITY_ORDER:
        raise ValueError(f"{where}: sensitivity must be public, personal or private")
    return Rule(
        tier=tier, app=raw.get("app"), type=raw.get("type"), digest=raw.get("digest"),
        digest_tier=raw.get("digest_tier", "index"), sensitivity=raw.get("sensitivity"), topic=raw.get("topic"),
    )


def parse(text: str, source: str = "policy") -> Policy:
    data = yaml.safe_load(text) or []
    if isinstance(data, dict):
        data = data.get("rules") or []
    if not isinstance(data, list):
        raise ValueError(f"{source}: expected a list of rules")
    rules = [_rule(r, f"{source} rule {i + 1}") for i, r in enumerate(data)]
    return Policy(rules + [_rule(r, "default") for r in DEFAULT_RULES], source)


def policy_path(config_dir: Path | None) -> Path | None:
    explicit = os.environ.get("WAKARI_INGEST_POLICY")
    if explicit:
        return Path(explicit).expanduser()
    if config_dir is not None:
        return config_dir / "ingest.yaml"
    return None


_cache: dict[str, tuple[float, Policy]] = {}


def load(config_dir: Path | None = None) -> Policy:
    """The current policy. Re-read when the file changes, so edits apply without a restart."""
    path = policy_path(config_dir)
    if path is None or not path.is_file():
        return parse("[]", "defaults")
    mtime = path.stat().st_mtime
    hit = _cache.get(str(path))
    if hit and hit[0] == mtime:
        return hit[1]
    try:
        pol = parse(path.read_text(), path.name)
    except Exception as e:  # a broken policy file must not stop intake; fall back loudly
        log.error("ingest policy %s is invalid, using defaults: %s", path, e)
        pol = parse("[]", "defaults")
    _cache[str(path)] = (mtime, pol)
    return pol
