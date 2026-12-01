"""Tie a candidate's resume to the same candidate's rows in spreadsheets, without keeping any name.

Within one run (or one GUI session) a resume and a spreadsheet that contain exactly the same person name are given the
same number: the resume is saved as ``candidateN.<ext>`` and that name becomes ``[CANDIDATE N]`` in the resume text and
in the spreadsheet, so the anonymized files can still be lined up with each other.

The name -> number table lives in this object, in memory only. It is never written to disk or logged, and it is gone when
the run ends (CLI) or the session is cleared (GUI). Only the number survives, inside the anonymized files.

Matching is deliberately strict ("exact same format"): the same words in the same order, ignoring case, accents and
separators (``Jane_Doe.pdf`` == ``Jane Doe``; ``Doe, Jane`` and ``Jane M. Doe`` are different). At least two words are
needed, so a lone first name never links anything. A name that would match two different resumes is not linked.

Whose name is a resume's own? Only two things count: its file name, and the first full name found in its body (not in
metadata, headers or footers), which on a resume is the candidate's heading. Other people mentioned in a resume
(references, managers) are therefore not linked to it. The detector sometimes glues a neighbouring word onto a name
("Contact Jane Doe"), so the words of that first name are compared as every run of two or more consecutive words.
"""

from __future__ import annotations

import re
from pathlib import Path
from typing import Iterable

from .models import NAME
from .naming import label, normalize_name, recruiter_label
from .extractors import registry
from .extractors.base import TAG_WORDS, next_number, used_numbers
from .extractors.xlsx_handler import CANDIDATE_ROLE, RECRUITER_ROLE, role_names

_COPY_SUFFIX = re.compile(r"\s*\(\d+\)$")  # "Jane Doe (1).pdf": a browser's duplicate marker, not part of the name
SHEET_EXTENSIONS = (".xlsx",)
_NOT_BODY = ("metadata", "header", "footer")  # locations that do not hold the candidate's own heading


def name_and_tag(stem: str) -> tuple[str | None, str]:
    """``Jane_Doe_resume (1)`` -> (``jane doe``, ``_resume``): generic words like resume/CV are not part of the name."""
    words = normalize_name(_COPY_SUFFIX.sub("", stem)).split()
    tag = "".join(f"_{w}" for w in words if w in TAG_WORDS)
    key = " ".join(w for w in words if w not in TAG_WORDS)
    return (key if " " in key else None), tag


def _key(text: str) -> str | None:
    key = normalize_name(text)
    return key if key.count(" ") >= 1 else None  # two or more words


def _runs(key: str) -> set[str]:
    """Every run of two or more consecutive words of a name: 'a b c' -> {'a b', 'b c', 'a b c'}."""
    words = key.split()
    return {" ".join(words[i:j]) for i in range(len(words)) for j in range(i + 2, len(words) + 1)}


def is_sheet(path: Path) -> bool:
    return path.suffix.lower() in SHEET_EXTENSIONS


class CandidateLinker:
    """In-memory link between names found in resumes and in spreadsheets. See the module docstring."""

    def __init__(self) -> None:
        self._key_number: dict[str, int] = {}
        self._file_number: dict[Path, int] = {}
        self._file_tag: dict[Path, str] = {}
        self._parts: dict[int, set[str]] = {}  # candidate number -> the words of their name
        self._sheet_numbers: set[int] = set()  # numbers given to candidates who are only in a spreadsheet (no resume)
        self._recruiter_number: dict[str, int] = {}  # recruiter name -> [RECRUITER N]
        self.ambiguous = 0  # names that matched more than one resume (a count only, never the names)

    # ------------------------------------------------------------------ building

    @property
    def active(self) -> bool:
        return bool(self._key_number or self._recruiter_number)

    @staticmethod
    def applies_to(files: Iterable[Path]) -> bool:
        """Any spreadsheet in the batch: its candidate and recruiter columns are numbered, and a resume in the same
        batch is tied to the rows that carry the same name."""
        return any(is_sheet(f) for f in files)

    @staticmethod
    def _name_findings(src: Path, engine) -> list:
        """Every NAME the detector finds in a file, in document order (dry run: nothing is written)."""
        handler = registry.handler_for(src.suffix)
        if handler is None:
            return []
        try:
            findings, _notes = handler.process(src, None, engine)
        except Exception:  # an unreadable file is reported by the real run; it just links nothing here
            return []
        return [f for f in findings if f.category == NAME and f.status == "anonymized"]

    @classmethod
    def _sheet_names(cls, src: Path, engine) -> set[str]:
        return {k for f in cls._name_findings(src, engine) if (k := _key(f.original))}

    @classmethod
    def _own_names(cls, src: Path, engine) -> set[str]:
        """The names a resume answers to: its file name and the first full name in its body."""
        keys: set[str] = set()
        stem, _tag = name_and_tag(src.stem)
        if stem:
            keys.add(stem)
        for f in cls._name_findings(src, engine):
            if f.location.startswith(_NOT_BODY):
                continue
            if key := _key(f.original):
                keys |= _runs(key)
                break
        return keys

    def plan(
        self,
        files: Iterable[Path],
        engine,
        folder: Path,
        taken: set[int],
        cache: dict | None = None,
        ignore: set[int] | None = None,
    ) -> None:
        """Find names shared by spreadsheets and resumes and reserve one candidate number per linked resume.

        ``engine`` must not have a linker attached (the caller passes ``engine.with_linker(None)``). ``taken`` collects the
        numbers reserved here, so ordinary files in the same run never reuse them. Numbers come only from the file
        names in ``folder`` (nothing is remembered from an earlier plan); ``ignore`` lists numbers whose files the
        caller is about to replace, which count as free. ``cache`` lets a caller that plans repeatedly (the GUI, one upload at a time) skip
        re-detecting files it has already looked at; it holds name keys in memory only and lives as long as the caller
        keeps it. Everything else is recomputed from the files each time.
        """
        files = [Path(f) for f in files]
        self._key_number, self._file_number, self._file_tag, self._parts, self.ambiguous = {}, {}, {}, {}, 0
        self._sheet_numbers, self._recruiter_number = set(), {}
        if not self.applies_to(files):
            return
        cache = cache if cache is not None else {}

        def keys_of(f: Path) -> set[str]:
            if f not in cache:
                cache[f] = self._sheet_names(f, engine) if is_sheet(f) else self._own_names(f, engine)
            return cache[f]

        sheets = [f for f in files if is_sheet(f)]
        sheet_keys: set[str] = set()
        owners: dict[str, list[Path]] = {}
        if any(not is_sheet(f) for f in files):  # resumes in the batch: tie them to the sheets that name them
            for f in sheets:
                sheet_keys |= keys_of(f)
            for f in files:
                if is_sheet(f):
                    continue
                for k in keys_of(f) & sheet_keys:
                    owners.setdefault(k, []).append(f)
        used = (used_numbers(folder) - (ignore or set())) | taken
        for k, paths in owners.items():
            if len(set(paths)) > 1:
                self.ambiguous += 1
                continue
            f = paths[0]
            if f not in self._file_number:
                n = next_number(used | set(self._file_number.values()))
                self._file_number[f] = n
                taken.add(n)
            self._key_number[k] = self._file_number[f]
            self._file_tag[f] = name_and_tag(f.stem)[1]
            self._parts.setdefault(self._file_number[f], set()).update(w for w in k.split() if len(w) >= 2)
        self._number_sheet_people(sheets, used, taken, cache)

    def _number_sheet_people(self, sheets: list[Path], used: set[int], taken: set[int], cache: dict) -> None:
        """Candidates named under a "Full name" / "Candidate" header who have no resume get a number of their own, and
        recruiters (a "Recruiter" header) get ``[RECRUITER N]``; the same name is the same number in every workbook."""
        for f in sheets:
            if (f, "roles") not in cache:
                cache[(f, "roles")] = role_names(f)
            roles = cache[(f, "roles")]
            for text in roles[CANDIDATE_ROLE]:
                k = _key(text)
                if k is None or k in self._key_number:
                    continue
                n = next_number(used | taken)
                taken.add(n)
                self._sheet_numbers.add(n)
                self._key_number[k] = n
                self._parts.setdefault(n, set()).update(w for w in k.split() if len(w) >= 2)
            for text in roles[RECRUITER_ROLE]:
                k = normalize_name(text)
                if k and k not in self._key_number and k not in self._recruiter_number:
                    self._recruiter_number[k] = len(self._recruiter_number) + 1

    # ------------------------------------------------------------------ lookups

    @property
    def reserved_numbers(self) -> frozenset[int]:
        """Every number this plan hands out (linked resumes and spreadsheet-only candidates): no other file may take it."""
        return frozenset(self._file_number.values()) | frozenset(self._sheet_numbers)

    @property
    def sheet_numbers(self) -> frozenset[int]:
        """Numbers handed to spreadsheet-only candidates: no resume may be saved under them."""
        return frozenset(self._sheet_numbers)

    def recruiter_label(self, text: str) -> str | None:
        """``[RECRUITER N]`` for a listed recruiter's full name (or the detector's slightly wider span around it)."""
        key = normalize_name(text)
        n = self._recruiter_number.get(key)
        if n is None and key.count(" ") >= 2:
            n = next((self._recruiter_number[r] for r in sorted(_runs(key), key=len, reverse=True) if r in self._recruiter_number), None)
        return recruiter_label(n) if n is not None else None

    def number_for_file(self, path: Path) -> int | None:
        return self._file_number.get(Path(path))

    def tag_for_file(self, path: Path) -> str:
        """The generic filename word to keep on the output (``"_resume"``), or an empty string."""
        return self._file_tag.get(Path(path), "")

    def parts_of(self, number: int) -> set[str]:
        """The words of a linked candidate's name (``{"jane", "doe"}``)."""
        return self._parts.get(number, set())

    def owner_of(self, cell_texts: Iterable[str]) -> int | None:
        """The candidate a spreadsheet row is about: the one whose full name is a whole cell of the row (None if the
        row has no linked name, or names two different candidates)."""
        found = {self._key_number[k] for t in cell_texts if (k := normalize_name(t)) in self._key_number}
        return found.pop() if len(found) == 1 else None

    def label_for(self, text: str) -> str | None:
        """``[CANDIDATE N]`` when this name (or the detector's slightly wider span around it) belongs to a linked
        resume, else None. The longest linked name inside the text wins."""
        key = normalize_name(text)
        n = self._key_number.get(key)
        if n is None and key.count(" ") >= 2:
            n = next((self._key_number[r] for r in sorted(_runs(key), key=len, reverse=True) if r in self._key_number), None)
        return label(n) if n is not None else None

    def state_id(self) -> tuple:
        """Changes whenever the set of links changes (used to decide whether files must be redone)."""
        return (frozenset(self._key_number.items()), frozenset(self._file_number.items()),
                frozenset(self._file_tag.items()), self.ambiguous, frozenset(self._recruiter_number.items()))

    @property
    def linked_files(self) -> int:
        return len(self._file_number)
