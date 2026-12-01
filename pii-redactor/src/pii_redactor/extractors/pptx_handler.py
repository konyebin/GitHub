"""PowerPoint (.pptx) handler: slides, notes, layouts/masters, tables, SmartArt, chart text,
comments, hyperlink targets, alt text and document properties."""

from __future__ import annotations

import re
from pathlib import Path

from pptx import Presentation

from ..engine import Engine
from ..models import NAME, Finding
from . import ooxml
from .base import Unit, process_units

extensions = (".pptx",)

_TEXT_PARTS = re.compile(
    r"^/ppt/(slides|notesSlides|slideLayouts|slideMasters|notesMasters|handoutMasters|diagrams|charts)/[^/]+\.xml$"
)
_COMMENT_PARTS = re.compile(r"^/ppt/(comments|authors)/[^/]+\.xml$|^/ppt/commentAuthors\.xml$")


def _part_labels(prs) -> dict[str, str]:
    labels: dict[str, str] = {}
    for i, slide in enumerate(prs.slides, start=1):
        labels[str(slide.part.partname)] = f"slide {i}"
        if slide.has_notes_slide:
            labels[str(slide.notes_slide.part.partname)] = f"slide {i} notes"
    return labels


def _fallback_label(name: str) -> str:
    stem = name.rsplit("/", 1)[-1].removesuffix(".xml")
    folder = name.split("/")[2]
    return f"{folder}/{stem}"


def _core_property_units(prs) -> list[Unit]:
    cp = prs.core_properties
    units: list[Unit] = []
    for field_name, force in (
        ("author", NAME), ("last_modified_by", NAME), ("title", None), ("subject", None),
        ("keywords", None), ("comments", None), ("category", None),
    ):
        value = getattr(cp, field_name, "") or ""

        def setter(v, f=field_name):
            setattr(cp, f, v)

        units.append(ooxml.ValueUnit(f"metadata: {field_name}", value, setter, force=force))
    return units


def collect_units(prs) -> list[Unit]:
    units: list[Unit] = []
    package = prs.part.package
    labels = _part_labels(prs)
    for part in package.iter_parts():
        name = str(part.partname)
        if _TEXT_PARTS.match(name):
            root, persist = ooxml.part_root(part)
            label = labels.get(name) or _fallback_label(name)
            units.extend(ooxml.paragraph_units(root, label, persist))
            units.extend(ooxml.attribute_units(root, label, persist))
            if "/charts/" in name:
                units.extend(ooxml.chart_value_units(root, label, persist))
        elif _COMMENT_PARTS.match(name):
            root, persist = ooxml.part_root(part)
            label = "comments"
            units.extend(ooxml.attribute_units(root, label, persist))
            units.extend(ooxml.comment_text_units(root, label, persist))
        elif name == "/docProps/app.xml":
            root, persist = ooxml.part_root(part)
            units.extend(ooxml.app_property_units(root, "metadata", persist))
        elif name == "/docProps/custom.xml":
            root, persist = ooxml.part_root(part)
            units.extend(ooxml.custom_property_units(root, "metadata", persist))
    units.extend(ooxml.hyperlink_units(package))
    units.extend(_core_property_units(prs))
    return units


def _notes(prs) -> list[str]:
    notes = []
    parts = [str(p.partname) for p in prs.part.package.iter_parts()]
    embedded = [p for p in parts if "/embeddings/" in p]
    if embedded:
        notes.append(f"{len(embedded)} embedded workbook/object(s) were not scanned (e.g. {embedded[0]})")
    if any(p.startswith("/ppt/media/") for p in parts):
        notes.append("images are not scanned (no OCR); text inside pictures is untouched")
    return notes


def process(src: Path, dst: Path | None, engine: Engine) -> tuple[list[Finding], list[str]]:
    prs = Presentation(str(src))
    units = collect_units(prs)
    findings = process_units(units, engine, str(src), str(dst or ""), apply=dst is not None)
    notes = _notes(prs)
    if dst is not None:
        if ooxml.drop_thumbnail(prs.part.package):
            notes.append("presentation thumbnail removed")
        prs.save(str(dst))
    return findings, notes
