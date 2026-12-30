"""Turn eCFR files into sections and passages, and work out when each was in force.

A passage is a run of whole paragraphs under one top-level paragraph, such as
§ 1024.35(b). Splitting on the document's own structure, instead of every N words, means
that changing one paragraph does not disturb the passages around it.
"""

from __future__ import annotations

import gzip
import re
import xml.etree.ElementTree as ET
from collections.abc import Iterator
from dataclasses import dataclass, field
from datetime import date
from pathlib import Path

MAX_WORDS = 180  # fits the 256-token limit of the smallest embedding model tried
SKIP = {"CITA", "XREF", "HEAD", "AUTH", "SOURCE", "SECAUTH", "EDNOTE", "EFFDNOT", "FTREF", "img"}
HEADINGS = {"HD1", "HD2", "HD3", "HED"}
MARKER = re.compile(r"^\(([A-Za-z]{1,5}|\d{1,3})\)")
# "Section 1024.17 Escrow Accounts" inside the official commentary
COMMENT_SECTION = re.compile(r"^(?:Section|§)\s*(\d{4}\.\d+)\b")
COMMENT_PARAGRAPH = re.compile(r"^(?:Paragraphs?\s+)?\d+\(([a-z])\)")


@dataclass(frozen=True)
class Passage:
    paragraph: str  # "b" for § 1024.35(b), or "" when there is none
    text: str  # starts with the title, if there is one
    title: str = ""  # the heading above, in commentary


@dataclass
class Section:
    regulation: str  # "12-1024"
    number: str  # "1024.35", or "Appendix A to Part 1024"
    kind: str  # rule, commentary, appendix
    heading: str
    passages: list[Passage] = field(default_factory=list)

    @property
    def key(self) -> tuple[str, str]:
        return self.kind, self.number

    @property
    def text(self) -> str:
        """Everything in order, showing a title once however many passages share it."""
        parts, title = [], ""
        for p in self.passages:
            parts.append(p.text.removeprefix(p.title + "\n") if p.title == title else p.text)
            title = p.title
        return "\n\n".join(parts)


def clean(text: str) -> str:
    """One spelling for quotes, dashes and spaces.

    The eCFR was re-typeset in 2023. Without this, a new dash would look like an amendment.
    """
    for fancy, plain in {"\u201c": '"', "\u201d": '"', "\u2018": "'", "\u2019": "'"}.items():
        text = text.replace(fancy, plain)
    text = re.sub(r"\s+", " ", text.replace("\u2011", "-"))  # \s includes non-breaking spaces
    return re.sub(r"\s*[\u2013\u2014]\s*| - ", "\u2014", text).strip()


def blocks(node: ET.Element) -> Iterator[tuple[bool, str]]:
    """The readable text of a section in order, as (is a heading, text)."""
    for child in node:
        if child.tag in SKIP:
            continue
        if child.tag == "TR":
            cells = [clean("".join(cell.itertext())) for cell in child]
            if any(cells):
                yield False, " | ".join(c for c in cells if c)
        elif child.tag in HEADINGS:
            if text := clean("".join(child.itertext())):
                yield True, text
        elif child.tag == "P" or child.tag.startswith("FP") or child.tag == "CAPTION":
            if text := clean("".join(child.itertext())):
                yield False, text
        else:  # DIV, TABLE, EXTRACT and other wrappers
            yield from blocks(child)


def top_level(paragraphs: list[str]) -> list[str]:
    """The top-level letter each paragraph sits under: ["a", "a", "a", "b", ...]."""
    markers = [m[1] if (m := MARKER.match(p)) else "" for p in paragraphs]
    current, found = "", []
    for i, marker in enumerate(markers):
        following = chr(ord(current) + 1) if current else "a"
        if marker == following:
            # (i), (v) and (x) are also Roman numerals. A Roman (i) is followed by (ii)
            # before the next letter appears.
            roman = {"i": "ii", "v": "vi", "x": "xi"}.get(marker)
            after = markers[i + 1 :]
            next_letter = chr(ord(marker) + 1)
            stop = after.index(next_letter) if next_letter in after else len(after)
            if not (roman and roman in after[:stop]):
                current = marker
        found.append(current)
    return found


def pack(paragraphs: list[str], letters: list[str], title: str = "") -> list[Passage]:
    """Join short neighbours, never across a top-level paragraph. Split only what is too long."""
    passages, group, words, letter = [], [], 0, None

    def flush():
        nonlocal group, words
        if group:
            text = "\n".join(([title] if title else []) + group)
            passages.append(Passage(letter or "", text, title))
        group, words = [], 0

    for paragraph, own in zip(paragraphs, letters, strict=True):
        for piece in split_long(paragraph):
            size = len(piece.split())
            if own != letter or words + size > MAX_WORDS:
                flush()
            letter = own
            group.append(piece)
            words += size
    flush()
    return passages


def split_long(paragraph: str) -> list[str]:
    if len(paragraph.split()) <= MAX_WORDS:
        return [paragraph]
    pieces, group = [], []
    for sentence in re.split(r"(?<=[.;:])\s+", paragraph):
        while len(words := sentence.split()) > MAX_WORDS:  # a sentence longer than a passage
            pieces.append(" ".join(group + words[: MAX_WORDS - len(group)]))
            sentence, group = " ".join(words[MAX_WORDS - len(group) :]), []
        if len(group) + len(words) > MAX_WORDS:
            pieces.append(" ".join(group))
            group = []
        group += words
    return pieces + ([" ".join(group)] if group else [])


def commentary(regulation: str, node: ET.Element) -> Iterator[Section]:
    """The official interpretations: one entry per section that they explain."""
    section, title, letter, waiting = None, "", "", []

    def finish():
        if section and waiting:
            section.passages += pack(waiting, [letter] * len(waiting), title)
        waiting.clear()

    for is_heading, text in blocks(node):
        # Some headings, such as "35(b) Scope.", are marked up as ordinary paragraphs.
        if not is_heading and not (COMMENT_PARAGRAPH.match(text) and len(text.split()) < 25):
            waiting.append(text)
            continue
        finish()
        if match := COMMENT_SECTION.match(text):
            if section and section.passages:
                yield section
            section = Section(regulation, match[1], "commentary", text)
            title = letter = ""
        else:
            title = text
            letter = m[1] if (m := COMMENT_PARAGRAPH.match(text)) else letter
    finish()
    if section and section.passages:
        yield section


def sections(regulation: str, xml: bytes) -> list[Section]:
    found: dict[tuple[str, str], Section] = {}
    for node in ET.fromstring(xml).iter():
        if node.tag not in ("DIV8", "DIV9"):
            continue
        heading = clean(node.findtext("HEAD") or "")
        if "[Reserved]" in heading:
            continue
        if node.tag == "DIV9" and "Supplement I" in heading:
            new = list(commentary(regulation, node))
        else:
            kind = "rule" if node.tag == "DIV8" else "appendix"
            text = [t for _, t in blocks(node)]
            letters = top_level(text) if kind == "rule" else [""] * len(text)
            number = clean(node.get("N", ""))
            new = [Section(regulation, number, kind, heading, pack(text, letters))]
        for section in new:
            if section.key in found:  # commentary on one section, split across subparts
                found[section.key].passages += section.passages
            elif section.passages:
                found[section.key] = section
    return list(found.values())


Span = tuple[date, date | None]  # from, up to but not including; None means still in force


@dataclass
class History:
    """One section through time."""

    section: Section  # the latest heading and details
    versions: list[tuple[Span, str]] = field(default_factory=list)
    passages: dict[Passage, list[Span]] = field(default_factory=dict)


def extend(spans: list[Span], span: Span) -> None:
    """Add a period, joining it to the last one if there is no gap."""
    if spans and spans[-1][1] == span[0]:
        spans[-1] = (spans[-1][0], span[1])
    else:
        spans.append(span)


def history(regulation: str, snapshots: list[tuple[date, bytes]]) -> list[History]:
    """Compare snapshots in date order. Unchanged text is kept once, with a longer period."""
    found: dict[tuple[str, str], History] = {}
    for i, (start, xml) in enumerate(snapshots):
        span = (start, snapshots[i + 1][0] if i + 1 < len(snapshots) else None)
        for section in sections(regulation, xml):
            entry = found.setdefault(section.key, History(section))
            entry.section = section
            last = entry.versions[-1] if entry.versions else None
            if last and last[1] == section.text and last[0][1] == start:
                entry.versions[-1] = ((last[0][0], span[1]), last[1])
            else:
                entry.versions.append((span, section.text))
            for passage in dict.fromkeys(section.passages):
                extend(entry.passages.setdefault(passage, []), span)
    return list(found.values())


def load(folder: Path) -> list[tuple[date, bytes]]:
    files = sorted(folder.glob("*.xml.gz"))
    return [(date.fromisoformat(f.name[:10]), gzip.decompress(f.read_bytes())) for f in files]
