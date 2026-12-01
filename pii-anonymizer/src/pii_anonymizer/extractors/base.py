"""Handler plumbing shared by every file format.

A format handler turns a file into a list of *units* (a paragraph, a PDF page, a metadata field ...).
Each unit knows its text, where it lives, and how to rewrite itself. ``process_units`` runs the two-pass
detection (document-wide learning, then per-unit anonymization) and returns the findings.
"""

from __future__ import annotations

import os
import re
from dataclasses import replace
from pathlib import Path
from typing import Callable, Iterable, Protocol

from ..engine import Engine
from ..models import NAME, Finding, Span
from ..naming import Numberer

SUFFIX = "__"  # legacy marker: files ending in "__" are anonymized outputs from earlier versions
PREFIX = "candidate"
TAG_WORDS = ("resume", "cv", "curriculum", "vitae")  # generic filename words kept on linked outputs: candidate3_resume.docx
_TAGS = rf"(?:_(?:{'|'.join(TAG_WORDS)}))*"
_CANDIDATE_FILE = re.compile(rf"^{PREFIX}(\d+){_TAGS}\.[A-Za-z0-9]+$", re.I)
_CANDIDATE_STEM = re.compile(rf"^{PREFIX}\d+{_TAGS}$", re.I)


def used_numbers(folder: Path) -> set[int]:
    """Numbers already taken by ``candidateN.<ext>`` files in ``folder``."""
    if not folder.is_dir():
        return set()
    return {int(m.group(1)) for p in folder.iterdir() if (m := _CANDIDATE_FILE.match(p.name))}


_RESUME_COPY = re.compile(rf"^{PREFIX}\d+{_TAGS}\.(?:docx|pptx)$", re.I)  # the types the tool writes as candidateN


def clear_resume_copies(folder: Path) -> int:
    """Delete the saved candidate copies (``candidateN[_resume].docx`` / ``.pptx``, nothing else) from ``folder`` so a
    run saves them afresh. Only regular files directly inside the folder that match that name are removed; returns how many."""
    if not folder.is_dir():
        return 0
    count = 0
    for p in folder.iterdir():
        if _RESUME_COPY.match(p.name) and p.is_file() and not p.is_symlink():
            p.unlink()
            count += 1
    return count


WIPED_TYPES = (".docx", ".xlsx")  # what a fresh run deletes from the anonymized files folder


def wipe_folder(folder: Path) -> int:
    """Delete every Word and Excel file (``.docx``, ``.xlsx``) inside ``folder`` and inside its subfolders: the anonymized
    resumes and workbooks an earlier run saved, plus ``candidateN.pptx`` (the one other kind of file the tool names
    itself, so a PowerPoint copy cannot throw the numbering off). The subfolders themselves stay, and so does
    everything else: other file types, Office lock files (``~$...``), links (never followed), anything outside the
    folder. Returns how many files were removed."""
    if not folder.is_dir():
        return 0
    count = 0
    for root, _dirs, names in os.walk(folder, followlinks=False):
        for name in names:
            p = Path(root) / name
            mine = p.suffix.lower() in WIPED_TYPES or bool(_RESUME_COPY.match(name))
            if mine and not name.startswith("~$") and p.is_file() and not p.is_symlink():
                p.unlink()
                count += 1
    return count


def next_number(taken: Iterable[int]) -> int:
    """Lowest free number: a gap left by a deleted file is filled first, otherwise the next one after the highest."""
    taken = set(taken)
    n = 1
    while n in taken:
        n += 1
    return n


def candidate_name(number: int, ext: str, tag: str = "") -> str:
    """``candidate3.docx``; ``tag`` (``"_resume"``) is the generic word the original filename carried."""
    return f"{PREFIX}{number}{tag}{ext.lower()}"


ANONYMIZED_PREFIX = "anonymized_"
ANONYMIZED_NAME_TYPES = (".xlsx",)  # workbooks keep their own name behind "anonymized_" instead of getting a candidate number


def uses_anonymized_name(ext: str) -> bool:
    return ext.lower() in ANONYMIZED_NAME_TYPES


def anonymized_path(folder: Path, src: Path, ext: str, taken: set[str] | None = None) -> Path:
    """``folder/anonymized_<original name><ext>``. The source workbooks are updated under the same name and run again, so
    a copy from an earlier run is *replaced* rather than numbered. Only two different sources that share a name in one
    run get `` (2)``, `` (3)`` ... (``taken`` collects the lower-cased names handed out during that run; files are only
    written after processing). The original name is kept as it is: workbooks are score sheets, not files named after
    a person."""
    taken = taken if taken is not None else set()
    base = ANONYMIZED_PREFIX + src.stem
    name, n = f"{base}{ext.lower()}", 1
    while name.lower() in taken:
        n += 1
        name = f"{base} ({n}){ext.lower()}"
    taken.add(name.lower())
    return folder / name


def candidate_path(folder: Path, ext: str, taken: set[int]) -> Path:
    """Reserve and return ``folder/candidateN<ext>``; ``taken`` collects numbers handed out during one run."""
    n = next_number(used_numbers(folder) | taken)
    taken.add(n)
    return folder / candidate_name(n, ext)


def number_of(path: Path) -> int | None:
    m = _CANDIDATE_FILE.match(path.name)
    return int(m.group(1)) if m else None


def output_extension(src: Path, handler_ext: str | None) -> str:
    return (handler_ext or src.suffix).lower()


def is_anonymized_output(path: Path) -> bool:
    """``candidateN.*``, ``anonymized_*.*`` (workbooks) and ``name__.*`` (older versions) are outputs and are never anonymized
    again."""
    return path.stem.endswith(SUFFIX) or path.stem.lower().startswith(ANONYMIZED_PREFIX) or bool(_CANDIDATE_STEM.match(path.stem))


class Unit:
    """One anonymizeable piece of text. Subclasses implement ``apply``."""

    location: str = ""
    text: str = ""
    force: str | None = None  # category to apply to the whole value (e.g. an author field -> NAME)
    url: bool = False  # URL-ish value: use URL-safe placeholders
    owner: int | None = None  # candidate number this text is about (a spreadsheet row of a linked candidate)

    def placeholder_for(self, span: Span) -> str:
        if not self.url:
            return span.placeholder
        if span.label:  # "[CANDIDATE 3]" -> "ANONYMIZED-CANDIDATE-3" (no brackets or spaces in URLs and sheet names)
            return "ANONYMIZED-" + re.sub(r"[^A-Za-z0-9]+", "-", span.label).strip("-")
        return f"ANONYMIZED-{span.category}"

    def apply(self, spans: list[Span]) -> None:  # pragma: no cover - interface
        raise NotImplementedError


class Handler(Protocol):
    extensions: tuple[str, ...]

    def process(self, src: Path, dst: Path | None, engine: Engine) -> tuple[list[Finding], list[str]]: ...


def forced_span(unit: Unit) -> list[Span]:
    text = unit.text
    start = len(text) - len(text.lstrip())
    end = len(text.rstrip())
    if end <= start:
        return []
    return [Span(start, end, unit.force or NAME, "metadata")]


def process_units(
    units: Iterable[Unit],
    engine: Engine,
    source: str,
    output: str,
    apply: bool = True,
    on_unit_done: Callable[[Unit], None] | None = None,
    learn_names: Iterable[str] = (),
) -> list[Finding]:
    units = [u for u in units if u.text and u.text.strip()]
    file_owner = engine.linker.number_for_file(Path(source)) if engine.linker is not None else None
    ctx = engine.prepare(
        (u.text for u in units if not u.force),
        extra_names=[u.text for u in units if u.force == NAME] + list(learn_names),
    )
    # Pass 1: find everything in every unit (nothing is changed yet), so numbers can follow the whole file.
    detected: list[tuple[Unit, list[Span], list]] = []
    for u in units:
        if u.force:
            spans, omitted = engine.relabel(u.text, forced_span(u), u.owner or file_owner), []
        else:
            spans, omitted = engine.detect_full(u.text, ctx)
            if u.owner or file_owner:  # a bare "Jane" on Jane Doe's row (or in Jane Doe's resume) is that candidate
                if u.owner:
                    spans = engine.owner_words(u.text, spans, u.owner)
                spans = engine.relabel(u.text, spans, u.owner or file_owner)
        detected.append((u, spans, omitted))

    # Number the values by first appearance: the same person (or email, phone, link) gets the same number in this file.
    numberer = Numberer([u.text[sp.start: sp.end] for u, spans, _o in detected for sp in spans if sp.category == NAME and not sp.label])
    findings: list[Finding] = []
    for u, spans, omitted in detected:
        spans = [sp if sp.label else replace(sp, label=numberer.label(sp.category, u.text[sp.start: sp.end])) for sp in spans]
        for sp in spans:
            findings.append(
                Finding(
                    source=source,
                    output=output,
                    location=u.location,
                    category=sp.category,
                    original=u.text[sp.start: sp.end],
                    placeholder=u.placeholder_for(sp),
                    detector=sp.detector,
                )
            )
        for om in omitted:
            findings.append(
                Finding(source, output, u.location, om.category, u.text[om.start: om.end], "", om.reason, "kept")
            )
        if not spans:
            continue
        if apply:
            u.apply(spans)
        if on_unit_done:
            on_unit_done(u)
    return findings


def replace_in_segments(
    seg_texts: list[str],
    editable: list[bool],
    spans: list[Span],
    placeholder: Callable[[Span], str],
) -> list[str]:
    """Rewrite text that is split over several runs, keeping each run's formatting.

    Spans refer to offsets in ``"".join(seg_texts)``. The placeholder lands in the first editable
    segment a span touches; the rest of the span is deleted from every segment it covers.
    """
    starts, pos = [], 0
    for t in seg_texts:
        starts.append(pos)
        pos += len(t)
    out = list(seg_texts)
    spans = sorted(spans, key=lambda s: s.start)
    for i, text in enumerate(seg_texts):
        if not editable[i]:
            continue
        a, b = starts[i], starts[i] + len(text)
        piece, cursor = [], a
        for sp in spans:
            if sp.end <= a or sp.start >= b:
                continue
            piece.append(text[cursor - a: max(sp.start, a) - a])
            owner = next(k for k in range(len(seg_texts)) if editable[k] and starts[k] + len(seg_texts[k]) > sp.start
                         and starts[k] < sp.end)
            if owner == i:
                piece.append(placeholder(sp))
            cursor = min(sp.end, b)
        piece.append(text[cursor - a:])
        out[i] = "".join(piece)
    return out
