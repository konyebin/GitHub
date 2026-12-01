"""Helpers shared by the .docx and .pptx handlers (both are zipped Office Open XML)."""

from __future__ import annotations

import re
from typing import Iterator

from lxml import etree

from ..models import NAME, Span
from .base import Unit, replace_in_segments

W = "http://schemas.openxmlformats.org/wordprocessingml/2006/main"
A = "http://schemas.openxmlformats.org/drawingml/2006/main"
C = "http://schemas.openxmlformats.org/drawingml/2006/chart"
XML_NS = "http://www.w3.org/XML/1998/namespace"

W_P, W_T, W_DELTEXT, W_INSTR = f"{{{W}}}p", f"{{{W}}}t", f"{{{W}}}delText", f"{{{W}}}instrText"
W_TAB, W_BR, W_CR = f"{{{W}}}tab", f"{{{W}}}br", f"{{{W}}}cr"
A_P, A_T, A_BR = f"{{{A}}}p", f"{{{A}}}t", f"{{{A}}}br"
C_V = f"{{{C}}}v"

REL_HYPERLINK = "http://schemas.openxmlformats.org/officeDocument/2006/relationships/hyperlink"
REL_THUMBNAIL = "http://schemas.openxmlformats.org/package/2006/relationships/metadata/thumbnail"

SAFE_PARSER = etree.XMLParser(resolve_entities=False, no_network=True, huge_tree=False)


# --------------------------------------------------------------------------- part access


def part_root(part):
    """Return ``(root, persist)`` for a package part: live element for XmlParts, parsed blob otherwise."""
    if getattr(part, "_element", None) is not None:
        return part._element, (lambda: None)
    root = etree.fromstring(part.blob, SAFE_PARSER)

    def persist() -> None:
        part._blob = etree.tostring(root, xml_declaration=True, encoding="UTF-8", standalone=True)

    return root, persist


def local(el) -> str:
    return etree.QName(el).localname


# --------------------------------------------------------------------------- text units


class XmlTextUnit(Unit):
    """Text spread over several XML text elements (runs) of one paragraph."""

    def __init__(self, location: str, segments: list[tuple[etree._Element | None, str]], persist=None):
        self.location = location
        self.segments = segments
        self.text = "".join(t for _el, t in segments)
        self._persist = persist

    def apply(self, spans: list[Span]) -> None:
        texts = [t for _el, t in self.segments]
        editable = [el is not None for el, _t in self.segments]
        new = replace_in_segments(texts, editable, spans, self.placeholder_for)
        for (el, _old), value in zip(self.segments, new):
            if el is None:
                continue
            el.text = value
            if el.tag in (W_T, W_DELTEXT) and (value[:1].isspace() or value[-1:].isspace()):
                el.set(f"{{{XML_NS}}}space", "preserve")
        if self._persist:
            self._persist()


class AttrUnit(Unit):
    """An XML attribute that may hold PII (alt text, revision author ...)."""

    def __init__(self, location: str, element, attr: str, force: str | None = None, persist=None):
        self.location = location
        self.el, self.attr, self.force, self._persist = element, attr, force, persist
        self.text = element.get(attr) or ""

    def apply(self, spans: list[Span]) -> None:
        new = replace_in_segments([self.text], [True], spans, self.placeholder_for)[0]
        self.el.set(self.attr, new)
        if self._persist:
            self._persist()


class ElementUnit(Unit):
    """A whole XML element whose text is a single value (custom property, chart cache value ...)."""

    def __init__(self, location: str, element, force: str | None = None, persist=None):
        self.location = location
        self.el, self.force, self._persist = element, force, persist
        self.text = element.text or ""

    def apply(self, spans: list[Span]) -> None:
        self.el.text = replace_in_segments([self.text], [True], spans, self.placeholder_for)[0]
        if self._persist:
            self._persist()


class ValueUnit(Unit):
    """A plain string with a setter callback (core properties, relationship targets, ...)."""

    def __init__(self, location: str, text: str, setter, force: str | None = None, url: bool = False):
        self.location, self.text, self._set, self.force, self.url = location, text or "", setter, force, url

    def apply(self, spans: list[Span]) -> None:
        self._set(replace_in_segments([self.text], [True], spans, self.placeholder_for)[0])


# --------------------------------------------------------------------------- paragraph walking


def _segments(p, para_tag: str, text_tags: dict[str, bool], fixed: dict[str, str], skip: set[str]):
    segs: list[tuple[etree._Element | None, str]] = []

    def walk(el) -> None:
        for ch in el:
            tag = ch.tag
            if not isinstance(tag, str) or tag == para_tag or tag in skip:
                continue
            if tag in text_tags:
                segs.append((ch, ch.text or ""))
            elif tag in fixed:
                segs.append((None, fixed[tag]))
            else:
                walk(ch)

    walk(p)
    return segs


def paragraph_units(root, label: str, persist, shapes: bool = True) -> Iterator[Unit]:
    """Yield one unit per word-processing (w:p) and DrawingML (a:p) paragraph below ``root``."""
    n = 0
    for p in root.iter(W_P):
        segs = _segments(p, W_P, {W_T: True, W_DELTEXT: True}, {W_TAB: "\t", W_BR: "\n", W_CR: "\n"}, {W_INSTR})
        if segs and any(t.strip() for _e, t in segs):
            n += 1
            where = f"{label}, para {n}"
            if any(local(a) == "tc" for a in p.iterancestors()):
                where += " (table cell)"
            yield XmlTextUnit(where, segs, persist)
        for instr in p.iter(W_INSTR):
            if instr.text and instr.text.strip():
                yield ElementUnit(f"{label}, field code", instr, persist=persist)
    m = 0
    for p in root.iter(A_P):
        segs = _segments(p, A_P, {A_T: True}, {A_BR: "\n"}, set())
        if segs and any(t.strip() for _e, t in segs):
            m += 1
            where = f"{label}, para {m}"
            shape = _shape_name(p) if shapes else ""
            if shape:
                where += f" [{shape}]"
            if any(local(a) == "tc" for a in p.iterancestors()):
                where += " (table cell)"
            yield XmlTextUnit(where, segs, persist)


def _shape_name(p) -> str:
    for anc in p.iterancestors():
        if local(anc) in ("sp", "graphicFrame", "pic", "cxnSp"):
            names = anc.xpath('.//*[local-name()="cNvPr"]/@name')
            return names[0] if names else ""
    return ""


_NUMERIC = re.compile(r"^[\s\d.,%$()+\-eE]*$")


def attribute_units(root, label: str, persist) -> Iterator[Unit]:
    """Alt text, revision/comment authors and other attribute-borne PII."""
    for el in root.iter():
        if not isinstance(el.tag, str):
            continue
        name = local(el)
        for attr in ("descr", "title"):
            if name in ("cNvPr", "docPr") and el.get(attr):
                yield AttrUnit(f"{label}, alt text", el, attr, persist=persist)
        for key in list(el.attrib):
            kname = etree.QName(key).localname
            if kname in ("author", "initials") and name in ("ins", "del", "comment", "moveFrom", "moveTo", "cmAuthor", "cm", "rPrChange", "pPrChange"):
                yield AttrUnit(f"{label}, revision/comment {kname}", el, key, force=NAME, persist=persist)
            elif name == "cmAuthor" and kname == "name":
                yield AttrUnit(f"{label}, comment author", el, key, force=NAME, persist=persist)
            elif name == "fldSimple" and kname == "instr":
                yield AttrUnit(f"{label}, field code", el, key, persist=persist)


def chart_value_units(root, label: str, persist) -> Iterator[Unit]:
    for v in root.iter(C_V):
        if v.text and v.text.strip() and not _NUMERIC.match(v.text):
            yield ElementUnit(f"{label}, chart value", v, persist=persist)


def comment_text_units(root, label: str, persist) -> Iterator[Unit]:
    """Legacy PowerPoint comments (<p:cm><p:text>...)."""
    for el in root.iter():
        if isinstance(el.tag, str) and local(el) == "text" and el.text and el.text.strip():
            yield ElementUnit(f"{label}, comment text", el, persist=persist)


def custom_property_units(root, label: str, persist) -> Iterator[Unit]:
    for el in root.iter():
        if isinstance(el.tag, str) and local(el) == "lpwstr" and el.text and el.text.strip():
            yield ElementUnit(f"{label}, custom property", el, persist=persist)


def app_property_units(root, label: str, persist) -> Iterator[Unit]:
    for el in root.iter():
        if not isinstance(el.tag, str) or not (el.text and el.text.strip()):
            continue
        if local(el) == "Manager":
            yield ElementUnit(f"{label}, manager", el, force=NAME, persist=persist)
        elif local(el) == "Company":
            yield ElementUnit(f"{label}, company", el, persist=persist)


def hyperlink_units(package) -> Iterator[Unit]:
    """External hyperlink targets (mailto:, linkedin URLs, ...) stored in relationship parts."""
    for part in package.iter_parts():
        for rel in list(part.rels.values()):
            if not rel.is_external or rel.reltype != REL_HYPERLINK:
                continue

            def setter(value, rel=rel):
                rel._target = value
                rel.__dict__.pop("target_ref", None)  # python-pptx caches target_ref (lazyproperty)

            yield ValueUnit(f"{part.partname} hyperlink", rel.target_ref, setter, url=True)


def drop_thumbnail(package) -> bool:
    """Remove the package thumbnail (a rendered picture of page one / slide one)."""
    rels = getattr(package, "_rels", None)
    if rels is None:
        return False
    removed = False
    for rid, rel in list(rels.items()):
        if rel.reltype == REL_THUMBNAIL:
            rels.pop(rid)
            removed = True
    return removed
