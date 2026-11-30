from pathlib import Path

import pytest

from wakari import chunking, events, extract
from wakari.config import normalise_base_path, parse_tokens
from wakari.inbox import capture_event, parse_capture
from wakari.rdfstore import decode, encode
from rdflib import BNode, Literal, URIRef
from rdflib.namespace import XSD


def test_parse_capture(sample_text):
    cap = parse_capture(sample_text)
    assert cap.capture_id == "2cc820fc-7597-4c15-a852-9a2e1a753250"
    assert cap.title == "Pricing idea"
    assert cap.topic == "Pricing idea"
    assert set(cap.sections) == {"Transcript", "Notes"}
    assert "usage based pricing" in cap.body_text()
    assert cap.started.isoformat() == "2026-11-30T12:18:27+00:00"


def test_parse_capture_without_front_matter():
    cap = parse_capture("Just some text\n\n## Notes\n\nmore")
    assert cap.title == "Untitled capture"
    assert cap.sections["Text"] == "Just some text"


def test_attachments_not_indexed():
    cap = parse_capture("# T\n\n## Transcript\n\nhello\n\n## Attachments\n\n- a.png\n\n## Summary\n\nshort")
    body = cap.body_text()
    assert "a.png" not in body and "short" in body


def test_capture_event(tmp_path: Path, sample_text):
    f = tmp_path / "2026-11-30-121827-dictation-pricing-idea.md"
    f.write_text(sample_text)
    ev = capture_event(f, tmp_path, f.read_bytes())
    events.validate(ev)
    assert ev["type"] == "wakari.capture.created.v1"
    assert events.subject_for(ev) == "wakari.evt.capture.capture.created"
    assert ev["data"]["markdown"] == sample_text
    assert ev["topichint"] == "Pricing idea"
    assert ev["time"] == "2026-11-30T12:18:27Z"
    # same content, same id; changed content, new id
    assert capture_event(f, tmp_path, f.read_bytes())["id"] == ev["id"]
    f.write_text(sample_text + "\n## Summary\n\nshort\n")
    assert capture_event(f, tmp_path, f.read_bytes())["id"] != ev["id"]


def test_event_validation():
    ok = events.fill_defaults({"type": "org.example.fitness.workout.completed.v1", "data": {"text": "5k"}}, "example-fitness")
    events.validate(ok)
    assert ok["source"] == "/apps/example-fitness"
    assert events.subject_for(ok) == "wakari.evt.example-fitness.workout.completed"
    with pytest.raises(events.InvalidEvent) as e:
        events.validate({**ok, "source": "/apps/Bad_Name"})
    assert e.value.field == "source"
    with pytest.raises(events.InvalidEvent):
        events.validate({**ok, "type": "nope"})
    with pytest.raises(events.InvalidEvent):
        events.validate({**ok, "sensitivity": "secret"})
    with pytest.raises(events.InvalidEvent):
        events.validate({**ok, "data": {"text": "x" * 300_000}})


def test_chunking_respects_paragraphs_and_overlap():
    paras = [f"Paragraph {i} " + "word " * 30 for i in range(10)]
    chunks = chunking.chunk_text("\n\n".join(paras), max_tokens=100, overlap=45)
    assert len(chunks) > 3
    assert all(chunking.approx_tokens(c) <= 100 + 45 for c in chunks)
    # overlap carries the previous paragraph forward
    assert chunks[1].startswith(chunks[0].split("\n\n")[-1])
    assert chunking.chunk_text("") == []


def test_chunking_splits_long_paragraph():
    text = " ".join(["word"] * 2000)
    chunks = chunking.chunk_text(text, max_tokens=200, overlap=0)
    assert len(chunks) >= 10


def test_extract_parse_filters_and_dedupes():
    raw = '```json\n{"topics":["work","Work","Dictation","pricing"],"people":[{"name":"I","about":""},{"name":"Priya","about":"x"},{"name":"priya","about":"y"},"Sam"],"organizations":["Acme"],"places":["Leeds"]}\n```'
    ex = extract.parse(raw)
    assert ex.topics == ["Work", "Pricing"]
    assert [p.name for p in ex.people] == ["Priya", "Sam"]
    assert [o.name for o in ex.organizations] == ["Acme"] and [p.name for p in ex.places] == ["Leeds"]
    assert extract.parse("not json").topics == []


@pytest.mark.parametrize("term", [
    URIRef("urn:wakari:doc:1"), BNode("b1"), Literal("plain"), Literal('quote " and\nnewline @ ^^'),
    Literal("hello", lang="en"), Literal("5", datatype=XSD.integer),
])
def test_term_roundtrip(term):
    assert decode(encode(term)) == term


def test_config_helpers():
    assert normalise_base_path("wakari/") == "/wakari"
    assert normalise_base_path("/") == ""
    assert parse_tokens("a:ABC, b:def\n# c:x") == {"a": "abc", "b": "def"}


def test_subject_matching():
    from wakari.web.busview import clean_pattern, subject_matches

    assert subject_matches("wakari.evt.>", "wakari.evt.capture.capture.created")
    assert subject_matches("wakari.evt.*.capture.created", "wakari.evt.capture.capture.created")
    assert not subject_matches("wakari.evt.*.workout.completed", "wakari.evt.capture.capture.created")
    assert not subject_matches("wakari.evt.>", "wakari.evt")
    assert subject_matches("wakari.evt.core.document.indexed", "wakari.evt.core.document.indexed")
    assert clean_pattern("bad subject!") == "wakari.evt.>"
