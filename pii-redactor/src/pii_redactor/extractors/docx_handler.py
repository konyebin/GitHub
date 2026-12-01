"""Word (.docx) handler: body, tables, headers/footers, footnotes, comments, tracked changes,
hyperlink targets, alt text and document properties."""

from __future__ import annotations

import re
from pathlib import Path

import docx

from ..engine import Engine
from ..models import NAME, Finding
from . import ooxml
from .base import Unit, process_units

extensions = (".docx",)

_TEXT_PARTS = re.compile(
    r"^/word/(document|header\d*|footer\d*|footnotes|endnotes|comments|commentsExtended|commentsIds)\.xml$"
    r"|^/word/diagrams/data\d*\.xml$"
)
_LABELS = {"document": "body", "footnotes": "footnotes", "endnotes": "endnotes", "comments": "comments"}


def _label(partname: str) -> str:
    stem = partname.rsplit("/", 1)[-1].removesuffix(".xml")
    if stem.startswith("header"):
        return "header" + stem[6:]
    if stem.startswith("footer"):
        return "footer" + stem[6:]
    if partname.startswith("/word/diagrams/"):
        return "smartart"
    return _LABELS.get(stem, stem)


def _core_property_units(d) -> list[Unit]:
    cp = d.core_properties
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


def collect_units(d) -> list[Unit]:
    units: list[Unit] = []
    package = d.part.package
    for part in package.iter_parts():
        name = str(part.partname)
        if _TEXT_PARTS.match(name):
            root, persist = ooxml.part_root(part)
            label = _label(name)
            units.extend(ooxml.paragraph_units(root, label, persist, shapes=False))
            units.extend(ooxml.attribute_units(root, label, persist))
        elif name == "/docProps/app.xml":
            root, persist = ooxml.part_root(part)
            units.extend(ooxml.app_property_units(root, "metadata", persist))
        elif name == "/docProps/custom.xml":
            root, persist = ooxml.part_root(part)
            units.extend(ooxml.custom_property_units(root, "metadata", persist))
    units.extend(ooxml.hyperlink_units(package))
    units.extend(_core_property_units(d))
    return units


def _notes(d) -> list[str]:
    notes = []
    embedded = [str(p.partname) for p in d.part.package.iter_parts() if "/embeddings/" in str(p.partname)]
    if embedded:
        notes.append(f"{len(embedded)} embedded object(s) were not scanned (e.g. {embedded[0]})")
    if any(str(p.partname).startswith("/word/media/") for p in d.part.package.iter_parts()):
        notes.append("images are not scanned (no OCR); text inside pictures is untouched")
    return notes


def process(src: Path, dst: Path | None, engine: Engine) -> tuple[list[Finding], list[str]]:
    d = docx.Document(str(src))
    units = collect_units(d)
    findings = process_units(units, engine, str(src), str(dst or ""), apply=dst is not None)
    notes = _notes(d)
    if dst is not None:
        if ooxml.drop_thumbnail(d.part.package):
            notes.append("document thumbnail removed")
        d.save(str(dst))
    return findings, notes
