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
