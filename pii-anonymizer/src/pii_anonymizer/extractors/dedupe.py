"""Spot a document that was already saved, so it is replaced instead of saved twice.

Only the *anonymized* outputs are compared (the originals are not kept anywhere): a new ``candidateN`` is a duplicate
of a saved one when it has the same extension, its size is within 5%, and its first five real sentences are
identical once normalized. Reading stops after those sentences, and only files of a similar size are opened.
"""

from __future__ import annotations

import re
import zipfile
from pathlib import Path

from lxml import etree

from . import ooxml
from .base import _CANDIDATE_FILE

SENTENCES = 5  # how many real sentences make up the fingerprint
MIN_SENTENCES = 3  # fewer than this and there is not enough text to say two files are the same: never a match
MIN_WORDS = 3  # a "real" sentence has at least this many words (skips bare headings, placeholder-only lines)
SIZE_TOLERANCE = 0.05

_PLACEHOLDER = re.compile(r"\[(?:NAME|EMAIL|PHONE|LINKEDIN)\]|\[(?:PERSON|EMAIL|PHONE|LINKEDIN|CANDIDATE|RECRUITER) \d+\]|ANONYMIZED-[A-Z0-9-]+")
_SENTENCE_END = re.compile(r"(?<=[.!?])\s+")
_NON_WORD = re.compile(r"[\W_]+", re.UNICODE)

W_NS = "http://schemas.openxmlformats.org/wordprocessingml/2006/main"
A_NS = "http://schemas.openxmlformats.org/drawingml/2006/main"
S_NS = "http://schemas.openxmlformats.org/spreadsheetml/2006/main"


def _paragraphs(path: Path):
    """Yield the text of paragraphs / cells in reading order, lazily."""
    suffix = path.suffix.lower()
    with zipfile.ZipFile(path) as z:
        if suffix == ".docx":
            root = etree.fromstring(z.read("word/document.xml"), ooxml.SAFE_PARSER)
            for p in root.iter(f"{{{W_NS}}}p"):
                yield "".join(t.text or "" for t in p.iter(f"{{{W_NS}}}t"))
        elif suffix == ".pptx":
            slides = sorted(
                (n for n in z.namelist() if re.fullmatch(r"ppt/slides/slide\d+\.xml", n)),
                key=lambda n: int(re.findall(r"\d+", n)[-1]),
            )
            for name in slides:
                root = etree.fromstring(z.read(name), ooxml.SAFE_PARSER)
                for p in root.iter(f"{{{A_NS}}}p"):
                    yield "".join(t.text or "" for t in p.iter(f"{{{A_NS}}}t"))
        elif suffix == ".xlsx":
            if "xl/sharedStrings.xml" in z.namelist():
                root = etree.fromstring(z.read("xl/sharedStrings.xml"), ooxml.SAFE_PARSER)
                for si in root.iter(f"{{{S_NS}}}si"):
                    yield "".join(t.text or "" for t in si.iter(f"{{{S_NS}}}t"))


def _normalize(text: str) -> str:
    return _NON_WORD.sub(" ", _PLACEHOLDER.sub(" ", text).lower()).strip()


def fingerprint(path: Path) -> str | None:
    """The first five real sentences, normalized; ``None`` when the file has fewer than three (or cannot be read)."""
    sentences: list[str] = []
    try:
        for paragraph in _paragraphs(path):
            for piece in _SENTENCE_END.split(paragraph):
                norm = _normalize(piece)
                if len(norm.split()) >= MIN_WORDS:
                    sentences.append(norm)
                    if len(sentences) == SENTENCES:
                        return "|".join(sentences)
    except (zipfile.BadZipFile, KeyError, etree.XMLSyntaxError, OSError):
        return None
    return "|".join(sentences) if len(sentences) >= MIN_SENTENCES else None


def similar_size(a: int, b: int) -> bool:
    return abs(a - b) <= SIZE_TOLERANCE * max(a, b)


def find_duplicate(new_file: Path, folder: Path, exclude: set[str] = frozenset()) -> Path | None:
    """A saved ``candidateN`` in ``folder`` that is the same document as ``new_file``, or ``None``.

    The lowest-numbered match wins. Files named in ``exclude`` (and ``new_file`` itself) are never matched.
    """
    if not folder.is_dir() or not new_file.exists():
        return None
    size, suffix = new_file.stat().st_size, new_file.suffix.lower()
    candidates = []
    for other in folder.iterdir():
        m = _CANDIDATE_FILE.match(other.name)
        if not m or other.suffix.lower() != suffix or other.name in exclude or other.resolve() == new_file.resolve():
            continue
        if other.is_file() and similar_size(size, other.stat().st_size):
            candidates.append((int(m.group(1)), other))
    if not candidates:
        return None
    wanted = fingerprint(new_file)
    if wanted is None:
        return None
    for _n, other in sorted(candidates):
        if fingerprint(other) == wanted:
            return other
    return None
