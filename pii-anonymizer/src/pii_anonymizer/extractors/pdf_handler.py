"""PDF handler: converts a text-based PDF to a clean, anonymized ``.docx``.

Text is pulled out of each page (reading order, one paragraph per text block), PII is replaced with its type
(``[NAME]``, ``[EMAIL]`` ...) and a new Word file is written from scratch. The PDF itself is never edited, so there
is nothing to un-anonymize: images, links, annotations, form fields, bookmarks and metadata are simply not carried over.
Layout is simplified (paragraphs only). Scanned/image-only pages have no text and are reported (no OCR).
"""

from __future__ import annotations

from pathlib import Path

import pymupdf

from ..engine import Engine
from ..models import Finding
from .base import process_units
from .docx_out import ParaUnit, write_docx

extensions = (".pdf",)
output_extension = ".docx"

_BOLD_FLAG = 16


def _page_paragraphs(page, number: int) -> list[ParaUnit]:
    paras: list[ParaUnit] = []
    for block in page.get_text("dict", sort=True).get("blocks", []):
        if block.get("type") != 0:
            continue
        lines, bold_chars, total = [], 0, 0
        for line in block.get("lines", []):
            spans = line.get("spans", [])
            text = "".join(s.get("text", "") for s in spans).strip()
            if not text:
                continue
            lines.append(text)
            for s in spans:
                n = len(s.get("text", "").strip())
                total += n
                if s.get("flags", 0) & _BOLD_FLAG or "bold" in s.get("font", "").lower():
                    bold_chars += n
        if lines:
            paras.append(
                ParaUnit("\n".join(lines), f"page {number}, paragraph {len(paras) + 1}", bold=total > 0 and bold_chars / total >= 0.6)
            )
    return paras


def process(src: Path, dst: Path | None, engine: Engine) -> tuple[list[Finding], list[str]]:
    doc = pymupdf.open(str(src))
    try:
        if doc.needs_pass:
            raise ValueError("PDF is password protected")
        notes: list[str] = []
        paras: list[ParaUnit] = []
        images = links = extras = image_only = 0
        for number, page in enumerate(doc, start=1):
            page_paras = _page_paragraphs(page, number)
            if page_paras:
                if paras:
                    page_paras[0].page_break = True
                paras.extend(page_paras)
            elif page.get_images():
                image_only += 1
            images += len(page.get_images())
            links += len(page.get_links())
            extras += len(list(page.annots() or [])) + len(list(page.widgets() or []))

        # The PDF's own author/title are not copied, but they teach the detector which names to look for.
        meta = doc.metadata or {}
        learn = [meta[k] for k in ("author",) if meta.get(k)]
        learn += [a.get("title", "") for page in doc for a in (x.info for x in (page.annots() or []))]
        embedded = doc.embfile_count()
    finally:
        doc.close()

    findings = process_units(paras, engine, str(src), str(dst or ""), apply=dst is not None, learn_names=learn)
    if image_only:
        notes.append(f"{image_only} page(s) contain only images (no text layer); not scanned (no OCR)")
    if embedded:
        notes.append(f"{embedded} embedded file(s) were not scanned or copied")
    dropped = [f"{n} {what}" for n, what in ((images, "image(s)"), (links, "link(s)"), (extras, "annotation(s)/form field(s)")) if n]
    notes.append("converted to .docx as plain anonymized text" + (f"; not carried over: {', '.join(dropped)}" if dropped else ""))
    if dst is not None:
        write_docx(dst, paras)
    return findings, notes
