"""Writes a brand-new, text-only .docx from already-anonymized paragraphs.

Used for formats that are *converted* (PDF, plain text). Nothing from the source file is carried over except the
anonymized text itself: no images, links, annotations, form fields, bookmarks, metadata, XMP or revision history. A
reader cannot recover anything because the original content never enters the new file.
"""

from __future__ import annotations

import re
from datetime import datetime, timezone
from pathlib import Path

import docx

from ..models import Span
from .base import Unit, replace_in_segments

# XML 1.0 cannot hold most control characters (a PDF may contain form feeds etc.)
_BAD_XML = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f\ufffe\uffff]")


class ParaUnit(Unit):
    """One output paragraph. ``out`` holds the anonymized text once ``apply`` has run."""

    def __init__(self, text: str, location: str, bold: bool = False, page_break: bool = False):
        self.text = text
        self.out = text
        self.location = location
        self.bold = bold
        self.page_break = page_break

    def apply(self, spans: list[Span]) -> None:
        self.out = replace_in_segments([self.text], [True], spans, self.placeholder_for)[0]


def clean_document() -> docx.document.Document:
    doc = docx.Document()
    cp = doc.core_properties
    now = datetime.now(timezone.utc).replace(microsecond=0, tzinfo=None)
    cp.author = cp.last_modified_by = cp.title = cp.subject = cp.keywords = cp.comments = cp.category = ""
    cp.created = cp.modified = now
    return doc


def write_docx(dst: Path, paras: list[ParaUnit]) -> None:
    doc = clean_document()
    for p in paras:
        para = doc.add_paragraph()
        if p.page_break:
            para.paragraph_format.page_break_before = True
        lines = _BAD_XML.sub("", p.out).split("\n")
        for i, line in enumerate(lines):
            run = para.add_run(line)
            run.bold = p.bold or None
            if i < len(lines) - 1:
                run.add_break()
    doc.save(str(dst))
