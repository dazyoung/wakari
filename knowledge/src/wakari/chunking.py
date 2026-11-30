"""Split text into overlapping chunks that respect paragraphs (knowledge-store.md §6 step 2).

Token counts are approximated as words × 1.3, which is close enough for English prose and avoids
shipping a tokenizer for every embedding model.
"""

from __future__ import annotations

import re


def approx_tokens(text: str) -> int:
    return int(len(text.split()) * 1.3) + 1


def _sentences(paragraph: str) -> list[str]:
    parts = re.split(r"(?<=[.!?])\s+", paragraph.strip())
    return [p for p in parts if p]


def _units(text: str, max_tokens: int) -> list[str]:
    """Paragraphs, with over-long paragraphs broken into sentences (and sentences into words)."""
    units: list[str] = []
    for para in re.split(r"\n\s*\n", text):
        para = para.strip()
        if not para:
            continue
        if approx_tokens(para) <= max_tokens:
            units.append(para)
            continue
        for sent in _sentences(para):
            if approx_tokens(sent) <= max_tokens:
                units.append(sent)
                continue
            words = sent.split()
            step = max(1, int(max_tokens / 1.3))
            units += [" ".join(words[i:i + step]) for i in range(0, len(words), step)]
    return units


def chunk_text(text: str, max_tokens: int = 500, overlap: int = 50) -> list[str]:
    units = _units(text, max_tokens)
    chunks: list[str] = []
    current: list[str] = []
    size = 0
    for u in units:
        t = approx_tokens(u)
        if current and size + t > max_tokens:
            chunks.append("\n\n".join(current))
            # carry trailing units forward as overlap
            carry: list[str] = []
            carried = 0
            for prev in reversed(current):
                pt = approx_tokens(prev)
                if carried + pt > overlap:
                    break
                carry.insert(0, prev)
                carried += pt
            current, size = carry, carried
        current.append(u)
        size += t
    if current:
        chunks.append("\n\n".join(current))
    return chunks
