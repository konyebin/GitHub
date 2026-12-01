"""Tiny pure helpers shared by the engine and the linker (kept apart so neither imports the other)."""

from __future__ import annotations

import re
import unicodedata

_WORD = re.compile(r"[^\W_]+")


def normalize_name(text: str) -> str:
    """'Jane_Doe', 'jane  DOE' and 'Jane Doé' all become 'jane doe'; word order is kept."""
    folded = "".join(c for c in unicodedata.normalize("NFD", text.casefold()) if not unicodedata.combining(c))
    return " ".join(_WORD.findall(folded))


def label(number: int) -> str:
    return f"[CANDIDATE {number}]"


def recruiter_label(number: int) -> str:
    return f"[RECRUITER {number}]"


# ------------------------------------------------------------------ numbered labels

LABEL_WORDS = {"NAME": "PERSON", "EMAIL": "EMAIL", "PHONE": "PHONE", "LINKEDIN": "LINKEDIN"}


def numbered(category: str, number: int) -> str:
    """``[PERSON 2]``, ``[EMAIL 1]`` ..."""
    return f"[{LABEL_WORDS.get(category, category)} {number}]"


def value_key(category: str, text: str) -> str:
    """What makes two detected values 'the same' inside one file (case, spacing and formatting are ignored)."""
    if category == "EMAIL":
        return text.strip().casefold()
    if category == "PHONE":
        digits = re.sub(r"\D", "", text)
        return digits[-10:] if len(digits) >= 10 else digits
    if category == "LINKEDIN":
        url = re.sub(r"^[a-z]+://", "", text.strip().casefold())
        return re.sub(r"^www\.", "", url).split("?")[0].rstrip("/")
    return normalize_name(text)


class Numberer:
    """Gives every distinct value in one file a stable number by order of first appearance.

    The same person is the same number everywhere in the file: ``Jane Doe``, ``JANE DOE`` and ``Jane M. Doe`` (same first
    and last word) are one person, and a lone ``Jane`` joins them when only one person in the file has that word.
    Nothing is remembered once the file has been processed.
    """

    def __init__(self, names: list[str]):
        # names: every detected name in document order, used to learn who the multi-word names are
        self._people: dict[tuple[str, str], str] = {}  # (first, last) -> key
        self._by_word: dict[str, set[str]] = {}
        for n in names:
            words = normalize_name(n).split()
            if len(words) >= 2:
                key = self._people.setdefault((words[0], words[-1]), f"{words[0]} {words[-1]}")
                for w in words:
                    self._by_word.setdefault(w, set()).add(key)
        self._numbers: dict[tuple[str, str], int] = {}
        self._counts: dict[str, int] = {}

    def _person(self, text: str) -> str:
        words = normalize_name(text).split()
        if len(words) >= 2:
            return self._people[(words[0], words[-1])]
        owners = self._by_word.get(words[0]) if words else None
        return next(iter(owners)) if owners and len(owners) == 1 else (words[0] if words else "")

    def label(self, category: str, text: str) -> str:
        key = self._person(text) if category == "NAME" else value_key(category, text)
        slot = (category, key)
        if slot not in self._numbers:
            self._counts[category] = self._counts.get(category, 0) + 1
            self._numbers[slot] = self._counts[category]
        return numbered(category, self._numbers[slot])
