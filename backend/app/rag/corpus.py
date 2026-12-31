"""The knowledge base: curated Markdown documents plus chunks generated from the menu seed.

Documents live in ``backend/knowledge/docs/*.md``; the menu seed and the service
schedule (``app.service_hours``) add generated sections. Each starts with a small
front matter block (``id``, ``title``, ``version``, ``topic`` and optionally
``safety: true``) and is split into one chunk per ``## Heading {#anchor}``
section. Sections are written to stand alone, and a section longer than
``MAX_CHUNK_CHARS`` is an error rather than being cut, so chunk boundaries and
IDs never move silently.

Chunk IDs are ``<doc_id>#<anchor>``. Anchors are written by hand (or derived
from menu IDs), so renaming a heading or adding a section does not renumber
anything. ``KNOWLEDGE_VERSION`` is a hash of every chunk; the embedding index
records it, and also each chunk's own hash, so a changed text is detected.

What is not here, on purpose: prices, stock, availability, waiting times and
order or service request status. Those change during service and come from
database tools.
"""

import hashlib
import json
import re
from collections.abc import Iterable, Mapping
from dataclasses import dataclass, field
from functools import cached_property, lru_cache
from pathlib import Path

from app.config import BACKEND_DIR
from app.rag.menu_knowledge import (
    GeneratedSection,
    allergen_mention_sections,
    menu_sections,
)
from app.rag.schedule_knowledge import schedule_sections
from app.rag.text import all_terms, clean_text
from app.redaction import SafeMessageError
from app.seed import CATALOG_VERSION, MENU_SEED, MenuSeed
from app.service_hours import SERVICE_SCHEDULE, ServiceSchedule

KNOWLEDGE_DIR = BACKEND_DIR / "knowledge" / "docs"
MAX_CHUNK_CHARS = 1200
MAX_DOCUMENT_BYTES = 64 * 1024
TOPICS = frozenset(
    {
        "policy",
        "service",
        "faq",
        "dietary",
        "allergen",
        "ingredient",
        "history",
        "offers",
        "menu",
    }
)
_DOC_ID = re.compile(r"^[a-z][a-z0-9_]{1,63}$")
_ANCHOR = re.compile(r"^[a-z0-9][a-z0-9-]{0,63}$")
_HEADING = re.compile(r"^##\s+(?P<heading>.+?)\s+\{#(?P<anchor>[^}\s]+)\}\s*$")
_FRONT_MATTER_LINE = re.compile(r"^(?P<key>[a-z_]+):\s*(?P<value>.*?)\s*$")


class KnowledgeDataError(SafeMessageError):
    """A knowledge document is malformed. A content error, caught by tests and at startup."""


@dataclass(frozen=True, slots=True)
class Chunk:
    id: str
    doc_id: str
    doc_title: str
    section: str
    text: str
    topic: str
    version: int
    food_ids: tuple[str, ...] = ()
    category: str | None = None
    food_type: str | None = None
    safety: bool = False

    @property
    def label(self) -> str:
        """Short, customer-facing reference, such as "Restaurant policies · Paying the bill"."""
        return f"{self.doc_title} · {self.section}"

    @property
    def embedding_title(self) -> str:
        return f"{self.doc_title}: {self.section}"

    @property
    def sha256(self) -> str:
        return _chunk_hash(self)

    def as_metadata(self) -> dict[str, object]:
        return {
            "id": self.id,
            "doc_id": self.doc_id,
            "doc_title": self.doc_title,
            "section": self.section,
            "topic": self.topic,
            "version": self.version,
            "food_ids": list(self.food_ids),
            "category": self.category,
            "food_type": self.food_type,
            "safety": self.safety,
        }


@lru_cache(maxsize=1024)
def _hash_of(canonical: str) -> str:
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()


def _chunk_hash(chunk: Chunk) -> str:
    canonical = json.dumps(
        {**chunk.as_metadata(), "text": chunk.text}, sort_keys=True, ensure_ascii=False
    )
    return _hash_of(canonical)


@dataclass(frozen=True)
class Corpus:
    chunks: tuple[Chunk, ...]
    catalog_version: str
    menu: tuple[MenuSeed, ...] = field(default=MENU_SEED, repr=False)

    @cached_property
    def version(self) -> str:
        canonical = json.dumps([chunk.sha256 for chunk in self.chunks])
        return hashlib.sha256(canonical.encode("utf-8")).hexdigest()[:16]

    @cached_property
    def by_id(self) -> Mapping[str, Chunk]:
        return {chunk.id: chunk for chunk in self.chunks}

    @cached_property
    def position(self) -> Mapping[str, int]:
        return {chunk.id: index for index, chunk in enumerate(self.chunks)}

    @cached_property
    def doc_ids(self) -> tuple[str, ...]:
        return tuple(dict.fromkeys(chunk.doc_id for chunk in self.chunks))

    @cached_property
    def dishes(self) -> Mapping[str, MenuSeed]:
        return {item.id: item for item in self.menu}

    @cached_property
    def dish_aliases(self) -> tuple[tuple[tuple[str, ...], str], ...]:
        """Token sequences that name exactly one dish, longest first."""
        return _dish_aliases(self.menu)


def _dish_aliases(menu: tuple[MenuSeed, ...]) -> tuple[tuple[tuple[str, ...], str], ...]:
    candidates: dict[tuple[str, ...], set[str]] = {}
    for item in menu:
        phrases = {item.name, item.id.replace("-", " "), *item.tags}
        for phrase in phrases:
            tokens = tuple(all_terms(phrase))
            if tokens:
                candidates.setdefault(tokens, set()).add(item.id)
    unique = [(tokens, next(iter(ids))) for tokens, ids in candidates.items() if len(ids) == 1]
    unique.sort(key=lambda entry: (-len(entry[0]), entry[0]))
    return tuple(unique)


def parse_document(text: str, *, source: str) -> tuple[dict[str, str], list[tuple[str, str, str]]]:
    """Front matter and ``(anchor, heading, text)`` sections of one Markdown document."""
    lines = text.splitlines()
    if not lines or lines[0].strip() != "---":
        raise KnowledgeDataError(f"{source}: missing front matter")
    try:
        end = next(index for index in range(1, len(lines)) if lines[index].strip() == "---")
    except StopIteration:
        raise KnowledgeDataError(f"{source}: unterminated front matter") from None
    meta: dict[str, str] = {}
    for line in lines[1:end]:
        if not line.strip():
            continue
        match = _FRONT_MATTER_LINE.match(line)
        if match is None or match["key"] in meta:
            raise KnowledgeDataError(f"{source}: malformed front matter")
        meta[match["key"]] = match["value"]
    sections: list[tuple[str, str, str]] = []
    current: tuple[str, str] | None = None
    body: list[str] = []
    for line in lines[end + 1 :]:
        if line.startswith("#"):
            match = _HEADING.match(line)
            if match is None:
                raise KnowledgeDataError(f"{source}: headings must be '## Title {{#anchor}}'")
            if current is not None:
                sections.append((*current, _paragraphs(body)))
            current, body = (match["anchor"], clean_text(match["heading"])), []
        elif current is None:
            if line.strip():
                raise KnowledgeDataError(f"{source}: text before the first section")
        else:
            body.append(line)
    if current is not None:
        sections.append((*current, _paragraphs(body)))
    return meta, sections


def _paragraphs(lines: list[str]) -> str:
    paragraphs = " ".join(line.strip() if line.strip() else "\n" for line in lines)
    return "\n".join(clean_text(part) for part in paragraphs.split("\n") if part.strip())


def _document_chunks(path: Path) -> list[Chunk]:
    source = path.name
    if path.stat().st_size > MAX_DOCUMENT_BYTES:
        raise KnowledgeDataError(f"{source}: larger than {MAX_DOCUMENT_BYTES} bytes")
    meta, sections = parse_document(path.read_text(encoding="utf-8"), source=source)
    if set(meta) - {"id", "title", "version", "topic", "safety"}:
        raise KnowledgeDataError(f"{source}: unknown front matter key")
    doc_id, title, topic = meta.get("id", ""), meta.get("title", ""), meta.get("topic", "")
    if not _DOC_ID.match(doc_id) or path.stem != doc_id:
        raise KnowledgeDataError(f"{source}: id must match the file name")
    if not title or topic not in TOPICS:
        raise KnowledgeDataError(f"{source}: needs a title and a known topic")
    version = meta.get("version", "")
    if not version.isdigit() or int(version) < 1:
        raise KnowledgeDataError(f"{source}: version must be a positive integer")
    safety = meta.get("safety", "false")
    if safety not in ("true", "false"):
        raise KnowledgeDataError(f"{source}: safety must be true or false")
    if not sections:
        raise KnowledgeDataError(f"{source}: no sections")
    return [
        Chunk(
            id=f"{doc_id}#{anchor}",
            doc_id=doc_id,
            doc_title=clean_text(title),
            section=heading,
            text=text,
            topic=topic,
            version=int(version),
            safety=safety == "true",
        )
        for anchor, heading, text in sections
    ]


def _generated_chunks(sections: Iterable[GeneratedSection], version: int) -> list[Chunk]:
    return [
        Chunk(
            id=f"{section.doc_id}#{section.anchor}",
            doc_id=section.doc_id,
            doc_title=section.doc_title,
            section=section.heading,
            text=section.text,
            topic=section.topic,
            version=version,
            food_ids=section.food_ids,
            category=section.category,
            food_type=section.food_type,
            safety=section.safety,
        )
        for section in sections
    ]


# Bump when the generated menu text changes shape (not needed for menu data changes,
# which change the chunk hashes by themselves).
GENERATED_VERSION = 1


def build_corpus(
    directory: Path = KNOWLEDGE_DIR,
    *,
    menu: tuple[MenuSeed, ...] = MENU_SEED,
    catalog_version: str = CATALOG_VERSION,
    schedule: ServiceSchedule | None = SERVICE_SCHEDULE,
) -> Corpus:
    """Load and validate every document. Raises ``KnowledgeDataError``.

    ``schedule`` adds the sections generated from the service hours; None leaves them
    out (the frozen corpus of the v2 benchmark, which predates them)."""
    paths = sorted(directory.glob("*.md"))
    if not paths:
        raise KnowledgeDataError("no knowledge documents found")
    chunks: list[Chunk] = []
    for path in paths:
        chunks.extend(_document_chunks(path))
    chunks.extend(_generated_chunks(menu_sections(menu), GENERATED_VERSION))
    chunks.extend(_generated_chunks(allergen_mention_sections(menu), GENERATED_VERSION))
    if schedule is not None:
        chunks.extend(_generated_chunks(schedule_sections(schedule, menu), GENERATED_VERSION))
    _validate(chunks, menu)
    return Corpus(chunks=tuple(chunks), catalog_version=catalog_version, menu=menu)


def _validate(chunks: list[Chunk], menu: tuple[MenuSeed, ...]) -> None:
    ids = [chunk.id for chunk in chunks]
    if len(set(ids)) != len(ids):
        duplicate = next(chunk_id for chunk_id in ids if ids.count(chunk_id) > 1)
        raise KnowledgeDataError(f"duplicate chunk id {duplicate}")
    menu_ids = {item.id for item in menu}
    for chunk in chunks:
        anchor = chunk.id.split("#", 1)[1]
        if not _ANCHOR.match(anchor):
            raise KnowledgeDataError(f"{chunk.id}: anchors use a-z, 0-9 and '-'")
        if not chunk.text or not chunk.section:
            raise KnowledgeDataError(f"{chunk.id}: empty section")
        if len(chunk.text) > MAX_CHUNK_CHARS:
            raise KnowledgeDataError(f"{chunk.id}: longer than {MAX_CHUNK_CHARS} characters")
        if not set(chunk.food_ids) <= menu_ids:
            raise KnowledgeDataError(f"{chunk.id}: unknown dish")


@lru_cache(maxsize=1)
def default_corpus() -> Corpus:
    """The shipped knowledge base, loaded once per process."""
    return build_corpus()
