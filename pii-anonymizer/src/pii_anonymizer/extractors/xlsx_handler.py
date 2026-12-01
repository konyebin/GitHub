"""Excel (.xlsx) handler: every sheet (hidden ones too), cell text, numbers that look like phone numbers, formula
text, comments and notes, headers/footers, hyperlinks, sheet names, tables, pivot caches, charts, drawings and
document properties.

The workbook is edited at the zip/XML level (no spreadsheet library), so formatting, formulas, charts, pivots and
everything else that is not anonymized come through byte for byte.
"""

from __future__ import annotations

import copy
import posixpath
import re
import zipfile
from pathlib import Path

from lxml import etree

from ..engine import Engine
from ..models import NAME, Finding, Span
from ..naming import normalize_name
from . import ooxml
from .base import Unit, process_units, replace_in_segments

extensions = (".xlsx",)

NS_MAIN = "http://schemas.openxmlformats.org/spreadsheetml/2006/main"
NS_R = "http://schemas.openxmlformats.org/officeDocument/2006/relationships"
NS_PKG_REL = "http://schemas.openxmlformats.org/package/2006/relationships"
REL_THUMB = "http://schemas.openxmlformats.org/package/2006/relationships/metadata/thumbnail"

T, R, RPH, IS, SI = (f"{{{NS_MAIN}}}{n}" for n in ("t", "r", "rPh", "is", "si"))
C, V, F, ROW = (f"{{{NS_MAIN}}}{n}" for n in ("c", "v", "f", "row"))

_STRING_LITERAL = re.compile(r'"(?:[^"]|"")*"')
_BIG_INT = re.compile(r"^\d{7,15}$")
_SHEET_BAD = re.compile(r"[\[\]:*?/\\]")
XML_SPACE = "{http://www.w3.org/XML/1998/namespace}space"


# --------------------------------------------------------------------------- units


class Cell(Unit):
    """Shared base: remembers which file part has to be written back."""

    def __init__(self, location: str, dirty: set, part: str):
        self.location, self._dirty, self._part = location, dirty, part

    def touch(self) -> None:
        self._dirty.add(self._part)


class TextRuns(Cell):
    """Text spread over several ``<t>`` elements (rich text runs) of one string."""

    def __init__(self, location, segments, dirty, part, force=None):
        super().__init__(location, dirty, part)
        self.segments = segments
        self.text = "".join(t for _el, t in segments)
        self.force = force

    def apply(self, spans: list[Span]) -> None:
        texts = [t for _el, t in self.segments]
        new = replace_in_segments(texts, [True] * len(texts), spans, self.placeholder_for)
        for (el, _old), value in zip(self.segments, new):
            el.text = value
            if value[:1].isspace() or value[-1:].isspace():
                el.set(XML_SPACE, "preserve")
        self.touch()


class ElementText(Cell):
    """One element holding one text value (``<v>``, header text, author ...)."""

    def __init__(self, location, element, dirty, part, force=None):
        super().__init__(location, dirty, part)
        self.el, self.force = element, force
        self.text = element.text or ""

    def apply(self, spans: list[Span]) -> None:
        self.el.text = replace_in_segments([self.text], [True], spans, self.placeholder_for)[0]
        self.touch()


class Attribute(Cell):
    def __init__(self, location, element, attr, dirty, part, force=None, url=False):
        super().__init__(location, dirty, part)
        self.el, self.attr, self.force, self.url = element, attr, force, url
        self.text = element.get(attr) or ""

    def apply(self, spans: list[Span]) -> None:
        self.el.set(self.attr, replace_in_segments([self.text], [True], spans, self.placeholder_for)[0])
        self.touch()


class NumberCell(Cell):
    """A number stored as a number (a phone number typed into a cell). If it is PII the cell becomes text."""

    def __init__(self, location, cell, value, dirty, part):
        super().__init__(location, dirty, part)
        self.cell, self.text = cell, value

    def apply(self, spans: list[Span]) -> None:
        new = replace_in_segments([self.text], [True], spans, self.placeholder_for)[0]
        for child in list(self.cell):
            if child.tag == V:
                self.cell.remove(child)
        self.cell.set("t", "inlineStr")
        inline = etree.SubElement(self.cell, IS)
        etree.SubElement(inline, T).text = new
        self.touch()


class FormulaBox:
    """A formula split into string literals (anonymizeable) and everything else (never touched, so it stays valid)."""

    def __init__(self, element):
        self.el = element
        text = element.text or ""
        self.parts: list[tuple[bool, str]] = []
        pos = 0
        for m in _STRING_LITERAL.finditer(text):
            if m.start() > pos:
                self.parts.append((False, text[pos: m.start()]))
            self.parts.append((True, m.group(0)[1:-1].replace('""', '"')))
            pos = m.end()
        if pos < len(text):
            self.parts.append((False, text[pos:]))

    def write(self) -> None:
        self.el.text = "".join(f'"{t.replace(chr(34), chr(34) * 2)}"' if lit else t for lit, t in self.parts)


class FormulaLiteral(Cell):
    def __init__(self, location, box: FormulaBox, index: int, dirty, part):
        super().__init__(location, dirty, part)
        self.box, self.index = box, index
        self.text = box.parts[index][1]

    def apply(self, spans: list[Span]) -> None:
        new = replace_in_segments([self.text], [True], spans, self.placeholder_for)[0]
        self.box.parts[self.index] = (True, new)
        self.box.write()
        self.touch()


class SheetName(Cell):
    """A sheet's tab name. Renaming keeps names legal (<= 31 characters, no ``[]:*?/\\``) and unique, and every
    formula, defined name, chart and pivot that points at the old name is updated."""

    url = True  # placeholders without brackets: ANONYMIZED-NAME

    def __init__(self, element, in_use: dict[str, str], renames: dict[str, str], dirty, part):
        super().__init__("sheet name", dirty, part)
        self.el, self.in_use, self.renames = element, in_use, renames
        self.text = element.get("name") or ""

    def apply(self, spans: list[Span]) -> None:
        new = replace_in_segments([self.text], [True], spans, self.placeholder_for)[0]
        new = _SHEET_BAD.sub("", new).strip("'")[:31] or "ANONYMIZED"
        self.in_use.pop(self.text.lower(), None)
        base, n = new, 1
        while new.lower() in self.in_use:
            n += 1
            suffix = f" ({n})"
            new = base[: 31 - len(suffix)] + suffix
        self.in_use[new.lower()] = new
        self.el.set("name", new)
        self.renames[self.text] = new
        self.touch()


# --------------------------------------------------------------------------- package helpers


def _resolve(base_part: str, target: str) -> str:
    if target.startswith("/"):
        return target.lstrip("/")
    return posixpath.normpath(posixpath.join(posixpath.dirname(base_part), target))


def _rels_name(part: str) -> str:
    folder, _, name = part.rpartition("/")
    return f"{folder}/_rels/{name}.rels" if folder else f"_rels/{name}.rels"


def _owner_of_rels(rels: str) -> str:
    folder, _, name = rels.rpartition("/")
    return posixpath.join(posixpath.dirname(folder), name.removesuffix(".rels")) if folder.endswith("_rels") else rels


def _si_segments(si) -> tuple[list[tuple[etree._Element, str]], list]:
    """Text elements of a rich-text string (without phonetic runs) and the phonetic ``<t>`` elements."""
    segs, phonetic = [], []
    for ch in si:
        if ch.tag == T:
            segs.append((ch, ch.text or ""))
        elif ch.tag == R:
            segs.extend((t, t.text or "") for t in ch if t.tag == T)
        elif ch.tag == RPH:
            phonetic.extend(t for t in ch if t.tag == T)
    return segs, phonetic


class Workbook:
    def __init__(self, zin: zipfile.ZipFile):
        self.zin = zin
        self.names = set(zin.namelist())
        self.roots: dict[str, etree._Element] = {}
        self.dirty: set[str] = set()

    def root(self, name: str):
        if name not in self.roots:
            self.roots[name] = etree.fromstring(self.zin.read(name), ooxml.SAFE_PARSER)
        return self.roots[name]

    def rels(self, part: str) -> list[tuple[str, str, str, bool]]:
        """``(id, type, resolved target, external)`` for a part's relationships."""
        name = _rels_name(part)
        if name not in self.names:
            return []
        out = []
        for rel in self.root(name):
            if not isinstance(rel.tag, str):
                continue
            external = rel.get("TargetMode") == "External"
            target = rel.get("Target") or ""
            out.append((rel.get("Id"), rel.get("Type") or "", target if external else _resolve(part, target), external))
        return out


# --------------------------------------------------------------------------- collection


CANDIDATE_ROLE, RECRUITER_ROLE = "candidate", "recruiter"
_CANDIDATE_HEADERS = {"full name", "candidate", "candidate name", "applicant", "applicant name"}
_NOT_NAMES = {"n a", "na", "tbd", "none", "unknown", "unassigned", "pending", "various", "other"}


def _cell_text(c, sst_texts: list[str]) -> str:
    """The text of a string cell (shared, inline or formula result); an empty string for anything else."""
    ctype = c.get("t")
    v = next((ch for ch in c if ch.tag == V), None)
    if ctype == "s" and v is not None and (v.text or "").strip().isdigit():
        i = int(v.text.strip())
        return sst_texts[i] if i < len(sst_texts) else ""
    if ctype == "inlineStr":
        inline = next((ch for ch in c if ch.tag == IS), None)
        return "".join(t for _el, t in _si_segments(inline)[0]) if inline is not None else ""
    if ctype == "str" and v is not None and v.text:
        return v.text
    return ""


def _row_owners(root, sst_texts: list[str], linker) -> dict[str, int]:
    """``row number -> candidate number`` for one sheet: rows whose cells hold the full name of a linked candidate."""
    owners: dict[str, int] = {}
    for row in root.iter(ROW):
        texts = [_cell_text(c, sst_texts) for c in row if c.tag == C]
        owner = linker.owner_of(texts)
        if owner is not None:
            owners[row.get("r") or ""] = owner
    return owners


def _header_role(text: str) -> str | None:
    key = normalize_name(text)
    if key in _CANDIDATE_HEADERS:
        return CANDIDATE_ROLE
    if key == "recruiter" or key.startswith("recruiter "):
        return RECRUITER_ROLE
    return None


def _column(ref: str) -> str:
    m = re.match(r"[A-Za-z]+", ref or "")
    return m.group().upper() if m else ""


def _row_no(row) -> int:
    try:
        return int(row.get("r") or 0)
    except ValueError:
        return 0


def _role_columns(root, sst_texts: list[str]) -> dict[str, tuple[str, int]]:
    """``column letter -> (role, header row)`` for the columns headed "Full name"/"Candidate" or "Recruiter"."""
    columns: dict[str, tuple[str, int]] = {}
    for row in root.iter(ROW):
        for c in row:
            col = _column(c.get("r") or "") if c.tag == C else ""
            if col and col not in columns and (role := _header_role(_cell_text(c, sst_texts))):
                columns[col] = (role, _row_no(row))
    return columns


def _role_of(c, columns: dict[str, tuple[str, int]]) -> str | None:
    """The role of a cell below a role header (the header cell itself is not a name)."""
    found = columns.get(_column(c.get("r") or ""))
    row = _row_no(c.getparent())
    return found[0] if found and row and row > found[1] else None


def _looks_like_name(text: str) -> bool:
    t = text.strip()
    return bool(t) and len(t) <= 60 and not re.search(r"[\d@]", t) and normalize_name(t) not in _NOT_NAMES


def _shared_texts(wb: Workbook) -> list[str]:
    name = "xl/sharedStrings.xml"
    return ["".join(t for _el, t in _si_segments(si)[0]) for si in wb.root(name).iter(SI)] if name in wb.names else []


def role_names(src: Path) -> dict[str, list[str]]:
    """Names under the "Full name"/"Candidate" and "Recruiter" column headers of every sheet, in sheet and row order.
    Used by the linker to number people who are only in a spreadsheet. Nothing is written; any problem gives no names."""
    out: dict[str, list[str]] = {CANDIDATE_ROLE: [], RECRUITER_ROLE: []}
    try:
        with zipfile.ZipFile(src) as zin:
            wb = Workbook(zin)
            if "xl/workbook.xml" not in wb.names:
                return out
            sst_texts = _shared_texts(wb)
            targets = {rid: target for rid, _t, target, ext in wb.rels("xl/workbook.xml") if not ext}
            for el in wb.root("xl/workbook.xml").iter(f"{{{NS_MAIN}}}sheet"):
                part = targets.get(el.get(f"{{{NS_R}}}id"))
                if not part or part not in wb.names:
                    continue
                root = wb.root(part)
                columns = _role_columns(root, sst_texts)
                for c in root.iter(C) if columns else ():
                    role = _role_of(c, columns)
                    text = _cell_text(c, sst_texts)
                    if role and _looks_like_name(text):
                        out[role].append(text.strip())
    except (zipfile.BadZipFile, etree.XMLSyntaxError, KeyError, OSError):
        return {CANDIDATE_ROLE: [], RECRUITER_ROLE: []}
    return out


def _word_in(text: str, parts: set[str]) -> bool:
    return any(normalize_name(w) in parts for w in re.findall(r"[^\W\d_]+", text))


def collect(wb: Workbook, linker=None) -> tuple[list[Unit], dict]:
    units: list[Unit] = []
    dirty = wb.dirty
    sst_name = "xl/sharedStrings.xml"
    sst_items = list(wb.root(sst_name).iter(SI)) if linker is not None and linker.active and sst_name in wb.names else []
    sst_texts = ["".join(t for _el, t in _si_segments(si)[0]) for si in sst_items]
    renames: dict[str, str] = {}

    # --- workbook: sheets ---------------------------------------------------
    book = wb.root("xl/workbook.xml")
    sheet_files: dict[str, str] = {}  # part name -> sheet name
    in_use: dict[str, str] = {}
    rel_target = {rid: target for rid, _t, target, ext in wb.rels("xl/workbook.xml") if not ext}
    sheet_elements = []
    for el in book.iter(f"{{{NS_MAIN}}}sheet"):
        name = el.get("name") or ""
        in_use[name.lower()] = name
        target = rel_target.get(el.get(f"{{{NS_R}}}id"))
        if target:
            sheet_files[target] = name
        sheet_elements.append(el)
    for el in sheet_elements:
        units.append(SheetName(el, in_use, renames, dirty, "xl/workbook.xml"))

    # --- sheets -------------------------------------------------------------
    shared_refs: dict[int, list[str]] = {}
    forced_sst: set[int] = set()  # shared strings that sit in a candidate/recruiter column: anonymized whole, as a name
    side_label: dict[str, str] = {}  # comments / drawings / tables part -> "<sheet>"
    link_cells: dict[str, dict[str, str]] = {}  # sheet part -> {relationship id: cell ref}
    for part, sheet in sheet_files.items():
        if part not in wb.names:
            continue
        root = wb.root(part)
        for rid, _type, target, ext in wb.rels(part):
            if not ext:
                side_label[target] = sheet
        for link in root.iter(f"{{{NS_MAIN}}}hyperlink"):
            rid = link.get(f"{{{NS_R}}}id")
            if rid:
                link_cells.setdefault(part, {})[rid] = link.get("ref") or ""
            for attr in ("display", "tooltip", "location"):
                if link.get(attr):
                    units.append(Attribute(f"{sheet}!{link.get('ref') or ''} hyperlink {attr}", link, attr, dirty, part))
        owners = _row_owners(root, sst_texts, linker) if sst_items or (linker is not None and linker.active) else {}
        columns = _role_columns(root, sst_texts) if linker is not None and linker.active else {}
        for c in root.iter(C):
            ref = c.get("r") or ""
            where = f"{sheet}!{ref}" if ref else f"{sheet}, row {c.getparent().get('r', '?')}"
            ctype = c.get("t")
            v = next((ch for ch in c if ch.tag == V), None)
            f = next((ch for ch in c if ch.tag == F), None)
            owner = owners.get(c.getparent().get("r") or "")
            role_force = NAME if columns and _role_of(c, columns) and _looks_like_name(_cell_text(c, sst_texts)) else None
            if role_force and ctype == "s" and v is not None and (v.text or "").strip().isdigit():
                forced_sst.add(int(v.text.strip()))  # the shared string is a name in a candidate/recruiter column
            if owner is not None and ctype == "s" and v is not None and (v.text or "").strip().isdigit():
                # A shared string is one entry for every cell that uses it, but "Jane" means a different candidate on
                # each row: give this cell its own copy of the text so it can be anonymized for this row alone.
                i = int(v.text.strip())
                if i < len(sst_items) and _word_in(sst_texts[i], linker.parts_of(owner)):
                    c.remove(v)
                    c.set("t", "inlineStr")
                    inline = etree.SubElement(c, IS)
                    for ch in sst_items[i]:
                        if ch.tag in (T, R):
                            inline.append(copy.deepcopy(ch))
                    dirty.add(part)
                    ctype, v = "inlineStr", None
            if ctype == "s" and v is not None and (v.text or "").strip().isdigit():
                shared_refs.setdefault(int(v.text.strip()), []).append(where)
            elif ctype == "inlineStr":
                inline = next((ch for ch in c if ch.tag == IS), None)
                if inline is not None:
                    segs, phonetic = _si_segments(inline)
                    if segs:
                        units.append(TextRuns(where, segs, dirty, part, force=role_force))
                        units[-1].owner = owner
                    units.extend(ElementText(f"{where} (phonetic)", t, dirty, part) for t in phonetic)
            elif ctype == "str" and v is not None and v.text and v.text.strip():
                units.append(ElementText(f"{where} (formula result)", v, dirty, part, force=role_force))
                units[-1].owner = owner
            elif ctype in (None, "n") and f is None and v is not None and v.text and _BIG_INT.match(v.text.strip()):
                units.append(NumberCell(f"{where} (number)", c, v.text.strip(), dirty, part))
            if f is not None and f.text and '"' in f.text:
                box = FormulaBox(f)
                units.extend(FormulaLiteral(f"{where} (formula)", box, i, dirty, part) for i, (lit, _t) in enumerate(box.parts) if lit and box.parts[i][1].strip())
        for hf in root.iter(f"{{{NS_MAIN}}}headerFooter"):
            for el in hf:
                if isinstance(el.tag, str) and el.text and el.text.strip():
                    units.append(ElementText(f"{sheet}, {etree.QName(el).localname}", el, dirty, part))
        for dv in root.iter(f"{{{NS_MAIN}}}dataValidation"):
            for attr in ("prompt", "promptTitle", "error", "errorTitle"):
                if dv.get(attr):
                    units.append(Attribute(f"{sheet}, validation {attr}", dv, attr, dirty, part))
            for ch in dv:
                if isinstance(ch.tag, str) and ch.text and '"' in ch.text:
                    box = FormulaBox(ch)
                    units.extend(FormulaLiteral(f"{sheet}, validation list", box, i, dirty, part) for i, (lit, _t) in enumerate(box.parts) if lit and box.parts[i][1].strip())

    # --- shared strings -------------------------------------------------------
    sst = "xl/sharedStrings.xml"
    if sst in wb.names:
        for index, si in enumerate(wb.root(sst).iter(SI)):
            refs = shared_refs.get(index, [])
            where = refs[0] if refs else "shared strings (unused entry)"
            if len(refs) > 1:
                where += f" (+{len(refs) - 1} more cell{'s' if len(refs) > 2 else ''})"
            segs, phonetic = _si_segments(si)
            if segs:
                units.append(TextRuns(where, segs, dirty, sst, force=NAME if index in forced_sst else None))
            units.extend(ElementText(f"{where} (phonetic)", t, dirty, sst) for t in phonetic)

    # --- every other part that can carry text ---------------------------------
    for name in sorted(wb.names):
        if not name.endswith(".xml") or name in (sst, "xl/workbook.xml") or name in sheet_files:
            continue
        label = side_label.get(name)
        if re.match(r"^xl/comments(?:[^/]*|/[^/]+)\.xml$", name):
            root, tag = wb.root(name), f"{{{NS_MAIN}}}"
            where = f"{label or name}"
            for author in root.iter(f"{tag}author"):
                units.append(ElementText(f"{where}, comment author", author, dirty, name, force=NAME))
            for comment in root.iter(f"{tag}comment"):
                at = f"{where}!{comment.get('ref') or ''} note"
                for text in comment.iter(f"{tag}text"):
                    segs, _ph = _si_segments(text)
                    if segs:
                        units.append(TextRuns(at, segs, dirty, name))
        elif name.startswith("xl/threadedComments/"):
            root = wb.root(name)
            for tc in root.iter():
                if isinstance(tc.tag, str) and etree.QName(tc).localname == "threadedComment":
                    at = f"{label or 'sheet'}!{tc.get('ref') or ''} comment"
                    for text in tc:
                        if isinstance(text.tag, str) and etree.QName(text).localname == "text" and (text.text or "").strip():
                            units.append(ElementText(at, text, dirty, name))
        elif name.startswith("xl/persons/"):
            for person in wb.root(name).iter():
                if isinstance(person.tag, str) and etree.QName(person).localname == "person":
                    if person.get("displayName"):
                        units.append(Attribute("comment author", person, "displayName", dirty, name, force=NAME))
                    if person.get("userId"):
                        units.append(Attribute("comment author id", person, "userId", dirty, name, force=NAME))
        elif re.match(r"^xl/(drawings|charts|diagrams)/[^/]+\.xml$", name):
            root = wb.root(name)
            where = label or name.rsplit("/", 1)[-1]
            persist = lambda n=name: dirty.add(n)
            units.extend(ooxml.paragraph_units(root, where, persist))
            units.extend(ooxml.attribute_units(root, where, persist))
            if "/charts/" in name:
                units.extend(ooxml.chart_value_units(root, where, persist))
        elif name.startswith("xl/tables/"):
            for col in wb.root(name).iter(f"{{{NS_MAIN}}}tableColumn"):
                units.append(Attribute(f"table {posixpath.basename(name)}, column name", col, "name", dirty, name))
        elif name.startswith("xl/pivotCache/"):
            for s in wb.root(name).iter(f"{{{NS_MAIN}}}s"):
                if s.get("v"):
                    units.append(Attribute(f"pivot cache {posixpath.basename(name)}", s, "v", dirty, name))
        elif name.startswith("xl/externalLinks/"):
            for v in wb.root(name).iter(V):
                if v.text and v.text.strip() and not re.fullmatch(r"[\d\s.,+\-eE%]*", v.text):
                    units.append(ElementText("external link cache", v, dirty, name))
        elif name == "docProps/core.xml":
            for el in wb.root(name):
                if not isinstance(el.tag, str) or not (el.text and el.text.strip()):
                    continue
                local = etree.QName(el).localname
                if local in ("creator", "lastModifiedBy"):
                    units.append(ElementText(f"metadata: {local}", el, dirty, name, force=NAME))
                elif local in ("title", "subject", "keywords", "description", "category", "contentStatus"):
                    units.append(ElementText(f"metadata: {local}", el, dirty, name))
        elif name == "docProps/app.xml":
            persist = lambda n=name: dirty.add(n)
            units.extend(ooxml.app_property_units(wb.root(name), "metadata", persist))
        elif name == "docProps/custom.xml":
            persist = lambda n=name: dirty.add(n)
            units.extend(ooxml.custom_property_units(wb.root(name), "metadata", persist))

    # --- external link targets (mailto:, profile URLs, file paths with user names) --------------------
    for name in sorted(wb.names):
        if not name.endswith(".rels"):
            continue
        owner = _owner_of_rels(name)
        for rel in wb.root(name):
            if not isinstance(rel.tag, str) or rel.get("TargetMode") != "External":
                continue
            where = side_label.get(owner) or sheet_files.get(owner) or owner
            if rel.get("Type", "").endswith("/hyperlink"):
                cell = link_cells.get(owner, {}).get(rel.get("Id") or "")
                where = f"{sheet_files.get(owner, where)}!{cell}" if cell else where
            unit = Attribute(f"{where} link target", rel, "Target", dirty, name, url=True)
            units.append(unit)

    return units, {"renames": renames, "sheet_files": sheet_files, "in_use": in_use}


# --------------------------------------------------------------------------- sheet renames


def _update_sheet_references(wb: Workbook, renames: dict[str, str]) -> None:
    """Point formulas, defined names, chart ranges and pivot sources at the renamed sheets."""
    if not renames:
        return

    def fix(text: str) -> str:
        for old, new in renames.items():
            quoted = f"'{new}'!"
            text = text.replace("'" + old.replace("'", "''") + "'!", quoted)
            text = re.sub(rf"(?<![\w'.]){re.escape(old)}!", lambda _m, q=quoted: q, text)
        return text

    for name in sorted(wb.names):
        if not name.endswith(".xml"):
            continue
        is_sheet = name.startswith("xl/worksheets/") or name.startswith("xl/chartsheets/")
        if not (is_sheet or name == "xl/workbook.xml" or name.startswith(("xl/charts/", "xl/pivotTables/", "xl/pivotCache/", "xl/tables/", "xl/drawings/"))):
            continue
        root = wb.root(name)
        changed = False
        for el in root.iter():
            if not isinstance(el.tag, str):
                continue
            local = etree.QName(el).localname
            if local in ("f", "definedName", "formula1", "formula2", "formula", "sqref") and el.text and "!" in el.text:
                new = fix(el.text)
                if new != el.text:
                    el.text, changed = new, True
            if local == "worksheetSource" and el.get("sheet") in renames:
                el.set("sheet", renames[el.get("sheet")])
                changed = True
        if changed:
            wb.dirty.add(name)

    app = "docProps/app.xml"
    if app in wb.names:
        for el in wb.root(app).iter():
            if isinstance(el.tag, str) and etree.QName(el).localname == "lpstr" and el.text in renames:
                el.text = renames[el.text]
                wb.dirty.add(app)


# --------------------------------------------------------------------------- entry point


def _notes(wb: Workbook) -> list[str]:
    notes = []
    names = wb.names
    if any(n.startswith("xl/embeddings/") for n in names):
        notes.append("embedded objects were not scanned")
    if any(n.startswith("xl/media/") for n in names):
        notes.append("images are not scanned (no OCR); text inside pictures is untouched")
    if "xl/connections.xml" in names or any(n.startswith("xl/queryTables/") for n in names):
        notes.append("data connections (connection strings) were not scanned")
    if any(n.startswith("customXml/") for n in names):
        notes.append("custom XML parts were not scanned")
    return notes


def process(src: Path, dst: Path | None, engine: Engine) -> tuple[list[Finding], list[str]]:
    with zipfile.ZipFile(src) as zin:
        wb = Workbook(zin)
        if "xl/workbook.xml" not in wb.names:
            raise ValueError("not an Excel workbook (xl/workbook.xml is missing)")
        units, state = collect(wb, getattr(engine, "linker", None))
        findings = process_units(units, engine, str(src), str(dst or ""), apply=dst is not None)
        notes = _notes(wb)
        if len(state["in_use"]) > 1:
            notes.append(f"{len(state['in_use'])} sheets scanned (hidden sheets included)")
        if dst is None:
            return findings, notes

        _update_sheet_references(wb, state["renames"])
        dropped: set[str] = set()
        rels_root = wb.root("_rels/.rels") if "_rels/.rels" in wb.names else None
        if rels_root is not None:
            for rel in list(rels_root):
                if isinstance(rel.tag, str) and rel.get("Type") == REL_THUMB:
                    dropped.add((rel.get("Target") or "").lstrip("/"))
                    rels_root.remove(rel)
                    wb.dirty.add("_rels/.rels")
            if dropped:
                notes.append("workbook thumbnail removed")
        with zipfile.ZipFile(dst, "w", zipfile.ZIP_DEFLATED) as zout:
            for info in zin.infolist():
                if info.filename in dropped:
                    continue
                if info.filename in wb.dirty:
                    data = etree.tostring(wb.roots[info.filename], xml_declaration=True, encoding="UTF-8", standalone=True)
                else:
                    data = zin.read(info.filename)
                zout.writestr(info, data, compress_type=zipfile.ZIP_DEFLATED)
    return findings, notes
