"""What must *not* be anonymized (schools, brands, places, user allowlist) and what must *always* be.

Everything is local: the bundled phrase lists live in ``data/`` and the user's own rules in a plain text file.

Rules file (``~/.pii-anonymizer/allowlist.txt`` by default, or ``PII_ANONYMIZER_RULES`` in the settings file)::

    # one phrase per line; matching ignores case, accents and punctuation
    Eastern Carolina University        <- never anonymize this

The file is an allowlist only. Text that must be anonymized is never stored: choosing "Anonymize" in the GUI applies to
that session and is not written anywhere.
"""

from __future__ import annotations

import os
import re
import unicodedata
from dataclasses import dataclass, field
from functools import lru_cache
from pathlib import Path
from typing import Iterable

from .models import NAME, PLACEHOLDERS
from .paths import path_setting

DATA_DIR = Path(__file__).resolve().parent / "data"
_WORD = re.compile(r"\w+")
_FORCE_LINE = re.compile(r"^!\s*(?:(" + "|".join(PLACEHOLDERS) + r")\s*:\s*)?(.+)$")

# Why a candidate name was held back (shown to the user as the "kept because" reason).
SCHOOL, BRAND, PLACE, SHAPE, NER_ORG, NER_PLACE, ALLOWLIST = (
    "school-list", "brand-list", "place-list", "org-pattern", "ner-organization", "ner-place", "allowlist",
)
REASON_TEXT = {
    SCHOOL: "matches a known school or university",
    BRAND: "matches a known company or brand",
    PLACE: "looks like a location (city, state, country, address)",
    SHAPE: "looks like an organization or address (University of X, X College, X Inc, 12 Main Street ...)",
    NER_ORG: "the language model tagged it as an organization or product",
    NER_PLACE: "the language model tagged it as a place",
    ALLOWLIST: "it is on your allowlist",
}


# ------------------------------------------------------------------ phrase matching


def _fold(word: str) -> str:
    return "".join(c for c in unicodedata.normalize("NFD", word.casefold()) if not unicodedata.combining(c))


def phrase_key(phrase: str) -> str:
    return " ".join(_fold(w) for w in _WORD.findall(phrase))


class PhraseSet:
    """Case/accent/punctuation-insensitive multi-word phrase lookup (longest match wins)."""

    def __init__(self, phrases: Iterable[str] = ()):
        self._keys: set[str] = set()
        self._max = 1
        for p in phrases:
            self.add(p)

    def add(self, phrase: str) -> None:
        key = phrase_key(phrase)
        if key:
            self._keys.add(key)
            self._max = max(self._max, key.count(" ") + 1)

    def __len__(self) -> int:
        return len(self._keys)

    def find(self, text: str, toks: list[tuple[int, int, str]] | None = None) -> list[tuple[int, int, str]]:
        """Non-overlapping matches as ``(start, end, key)``; a phrase never spans a line break."""
        if not self._keys:
            return []
        toks = toks if toks is not None else tokenize_keys(text)
        out: list[tuple[int, int, str]] = []
        i, n = 0, len(toks)
        while i < n:
            hit = None
            for size in range(min(self._max, n - i), 0, -1):
                j = i + size - 1
                if size > 1 and not _joined(text, toks, i, j):
                    continue
                key = " ".join(t[2] for t in toks[i: j + 1])
                if key in self._keys:
                    hit = (toks[i][0], toks[j][1], key, j)
                    break
            if hit:
                out.append(hit[:3])
                i = hit[3] + 1
            else:
                i += 1
        return out


def tokenize_keys(text: str) -> list[tuple[int, int, str]]:
    return [(m.start(), m.end(), _fold(m.group())) for m in _WORD.finditer(text)]


def _joined(text: str, toks, i: int, j: int) -> bool:
    """True if tokens i..j are close together on one line (gaps of at most 3 non-newline characters)."""
    for k in range(i, j):
        gap = text[toks[k][1]: toks[k + 1][0]]
        if len(gap) > 3 or "\n" in gap or "\r" in gap:
            return False
    return True


# ------------------------------------------------------------------ organization shapes

_CAP = r"[A-Z\u00c0-\u00d6\u00d8-\u00de][\w'\u2019\-]*"
_SUFFIX = (
    r"University|College|Institute|Polytechnic|Seminary|Academy|Conservatory|School|Hospital|Clinic|Foundation|"
    r"Association|Society|Museum|Library|Bank|Inc|LLC|Ltd|Corp|Corporation|Company|Group|Partners|Associates|"
    r"Technologies|Systems|Solutions|Laboratories|Labs|Studios|Airlines|Airways|Council|Agency|Department|"
    r"Institution|Holdings|Industries|International|Enterprises|Consulting|Ventures|Capital|Center|Centre|"
    r"Street|Avenue|Road|Boulevard|Highway|Plaza"
)
_PREFIX = (
    r"University|College|Institute|School|Academy|Bank|Department|Ministry|Port|City|County|State|Town|"
    r"Province|Republic|Kingdom|Museum|Hospital|Society|Association|Council|Church"
)
_STREET = (
    r"Street|St|Avenue|Ave|Road|Rd|Boulevard|Blvd|Drive|Dr|Lane|Ln|Court|Ct|Way|Parkway|Pkwy|Highway|Hwy|Place|Pl|"
    r"Circle|Terrace|Trail|Square|Sq"
)
SHAPE_RES = [
    # "123 Martin Luther King Jr Blvd." - anchored on the house number so ordinary names are not caught
    re.compile(rf"(?<![\w'\u2019])\d{{1,6}}[ \t]+(?:{_CAP}\.?[ \t]+){{1,4}}(?:{_STREET})\b\.?"),
    # "Eastern Carolina University", "Acme Inc.", "Penn State"
    re.compile(rf"(?<![\w'\u2019])(?:{_CAP}[ \t]+){{1,3}}(?:(?:{_SUFFIX})\b\.?|State\b)"),
    # "University of North Carolina at Chapel Hill", "Bank of America", "City of Hope"
    re.compile(
        rf"(?<![\w'\u2019])(?:{_PREFIX})[ \t]+(?:of|for)[ \t]+(?:the[ \t]+)?{_CAP}"
        rf"(?:[ \t]+(?:(?:of|at|the)[ \t]+)?{_CAP}){{0,4}}"
    ),
]


EDUCATION_RE = re.compile(
    r"\b(?:universit\w*|college|school|institute|academy|degree|bachelor\w*|master\w*|ph\.?d|b\.?[sa]\.?|m\.?[sa]\.?|"
    r"mba|gpa|graduat\w*|alumn\w*|education|diploma|major|minor|cum laude|coursework|campus)\b",
    re.I,
)


def education_context(text: str) -> bool:
    """True when the text talks about schooling, so a lone organization-looking word is probably a school."""
    return bool(EDUCATION_RE.search(text))


# A one-word place such as "Austin" or "Jordan" is also a first name, so it only counts as a location with context.
_PLACE_BEFORE = re.compile(
    r"(?:\b(?:in|at|near|from|to|around|outside|within|across|throughout|relocat\w+ to|based in|located in)"
    r"|\b(?:location|city|town|state|province|country|region|address|hometown|residence|based)\s*[:\-\u2013])\s*$",
    re.I,
)
_PLACE_AFTER_COMMA = re.compile(r"^[ \t]*,[ \t]*(?:(?P<code>[A-Z]{2})\b|(?P<word>[A-Z][\w.'\u2019-]+))")
_NEXT_CAP_WORD = re.compile(r"^[ \t]+[A-Z\u00c0-\u00de][a-z\u00df-\u00ff]")


def shape_ranges(text: str) -> list[tuple[int, int, str]]:
    out = []
    for rx in SHAPE_RES:
        out.extend((m.start(), m.end(), SHAPE) for m in rx.finditer(text))
    return out


_CORE_SUFFIX = re.compile(
    r"^(?:The\s+)?(.+?)\s+(?:University|College|Institute|Polytechnic|Seminary|Academy|School|Hospital|Foundation|"
    r"Inc|LLC|Ltd|Corp|Corporation|Company|Group)\.?$"
)
_CORE_PREFIX = re.compile(r"^(?:University|College|Institute)\s+of\s+(.+)$")


def org_core(phrase: str) -> str | None:
    """'Eastern Carolina University' -> 'Eastern Carolina' (two or more words only), so later short mentions match."""
    for rx in (_CORE_SUFFIX, _CORE_PREFIX):
        m = rx.match(" ".join(phrase.split()))
        if m and len(_WORD.findall(m.group(1))) >= 2 and " at " not in m.group(1):
            return m.group(1)
    return None


# ------------------------------------------------------------------ rules files


def default_rules_path() -> Path:
    return path_setting("PII_ANONYMIZER_RULES") or Path.home() / ".pii-anonymizer" / "allowlist.txt"


def parse_rules(lines: Iterable[str]) -> tuple[list[str], list[tuple[str, str]]]:
    allow: list[str] = []
    force: list[tuple[str, str]] = []
    for raw in lines:
        line = raw.strip()
        if not line or line.startswith("#"):
            continue
        if _FORCE_LINE.match(line):  # "!phrase" (always anonymize) is no longer read: it would store the PII itself
            continue
        allow.append(line)
    return allow, force


def save_rule(path: Path, phrase: str, mode: str, category: str = NAME) -> None:
    """Remember an allowlist entry. ``mode="anonymize"`` only removes the phrase from the allowlist: text that must be
    anonymized is never written to disk (the file is a list of things to keep, not of the PII itself)."""
    phrase = " ".join(phrase.split())
    if not phrase or phrase.startswith(("#", "!")) or "\n" in phrase:
        raise ValueError("unusable phrase")
    key = phrase_key(phrase)
    existing = path.read_text(encoding="utf-8").splitlines() if path.exists() else []
    kept = []
    for line in existing:
        body = line.strip()
        m = _FORCE_LINE.match(body)
        body = m.group(2) if m else body
        if body.startswith("#") or phrase_key(body) != key:
            kept.append(line)
    if mode == "allow":
        kept.append(phrase)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("\n".join(kept) + "\n", encoding="utf-8")


def save_rules(path: Path, rules: Iterable[tuple[str, str, str]]) -> int:
    """Save many decisions at once, ``(phrase, mode, category)`` each; one read and one write. Returns how many.

    Only ``allow`` phrases are stored. A ``anonymize`` decision removes the phrase from the file and is not recorded."""
    existing = path.read_text(encoding="utf-8").splitlines() if path.exists() else []
    decided: dict[str, str | None] = {}
    for phrase, mode, category in rules:
        phrase = " ".join(phrase.split())
        if not phrase or phrase.startswith(("#", "!")) or "\n" in phrase or not phrase_key(phrase):
            raise ValueError("unusable phrase")
        decided[phrase_key(phrase)] = phrase if mode == "allow" else None
    kept = []
    for line in existing:
        body = line.strip()
        m = _FORCE_LINE.match(body)
        body = m.group(2) if m else body
        if body.startswith("#") or phrase_key(body) not in decided:
            kept.append(line)
    kept.extend(v for v in decided.values() if v)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("\n".join(kept) + "\n", encoding="utf-8")
    return len(decided)


@lru_cache(maxsize=1)
def _single_places() -> PhraseSet:
    try:
        return PhraseSet((DATA_DIR / "places_single.txt").read_text(encoding="utf-8").splitlines())
    except FileNotFoundError:
        return PhraseSet()


@lru_cache(maxsize=1)
def _bundled() -> tuple[tuple[str, PhraseSet], ...]:
    sets = []
    for fname, reason in (("schools.txt", SCHOOL), ("brands.txt", BRAND), ("places.txt", PLACE)):
        try:
            text = (DATA_DIR / fname).read_text(encoding="utf-8")
        except FileNotFoundError:
            continue
        sets.append((reason, PhraseSet(text.splitlines())))
    return tuple(sets)


# ------------------------------------------------------------------ policy


@dataclass
class Scan:
    allow: list[tuple[int, int]] = field(default_factory=list)
    force: list[tuple[int, int, str]] = field(default_factory=list)  # (start, end, category)
    vetoes: list[tuple[int, int, str]] = field(default_factory=list)  # (start, end, reason)


class Policy:
    """Bundled exclusions plus the user's allow / always-anonymize phrases."""

    def __init__(
        self,
        exclusions: bool = True,
        allow: Iterable[str] = (),
        force: Iterable[tuple[str, str]] = (),
    ):
        self.exclusions = exclusions
        self.allow_phrases: dict[str, str] = {}
        self.force_phrases: dict[str, tuple[str, str]] = {}
        for p in allow:
            if phrase_key(p):
                self.allow_phrases[phrase_key(p)] = p
        for p, cat in force:
            if phrase_key(p):
                self.force_phrases[phrase_key(p)] = (p, cat)
        for key in self.force_phrases:  # a phrase cannot be both
            self.allow_phrases.pop(key, None)
        self._allow = PhraseSet(self.allow_phrases.values())
        self._force = PhraseSet(p for p, _ in self.force_phrases.values())

    # -- construction

    @classmethod
    def load(cls, extra_files: Iterable[Path] = (), exclusions: bool = True, use_default_file: bool = True) -> "Policy":
        paths = ([default_rules_path()] if use_default_file else []) + list(extra_files)
        allow: list[str] = []
        force: list[tuple[str, str]] = []
        for p in paths:
            if p.exists():
                a, f = parse_rules(p.read_text(encoding="utf-8").splitlines())
                allow += a
                force += f
        return cls(exclusions, allow, force)

    def derive(self, allow: Iterable[str] = (), force: Iterable[tuple[str, str]] = ()) -> "Policy":
        """A new policy with extra session rules; the newest decision about a phrase wins."""
        allow, force = list(allow), list(force)
        new_allow = {k: v for k, v in self.allow_phrases.items() if k not in {phrase_key(p) for p, _ in force}}
        new_force = {k: v for k, v in self.force_phrases.items() if k not in {phrase_key(p) for p in allow}}
        merged_allow = list(new_allow.values()) + allow
        merged_force = list(new_force.values()) + force
        return Policy(self.exclusions, merged_allow, merged_force)

    @property
    def rule_counts(self) -> dict[str, int]:
        return {"allow": len(self.allow_phrases), "anonymize": len(self.force_phrases)}

    # -- scanning

    def scan(self, text: str) -> Scan:
        toks = tokenize_keys(text)
        out = Scan()
        out.allow = [(a, b) for a, b, _ in self._allow.find(text, toks)]
        out.force = [(a, b, self.force_phrases[k][1]) for a, b, k in self._force.find(text, toks)]
        if self.exclusions:
            for reason, phrases in _bundled():
                out.vetoes += [(a, b, reason) for a, b, _ in phrases.find(text, toks)]
            out.vetoes += shape_ranges(text)
            out.vetoes += self._place_ranges(text, toks, out.vetoes)
        return out

    @staticmethod
    def _place_ranges(text: str, toks, already: list[tuple[int, int, str]]) -> list[tuple[int, int, str]]:
        """One-word places, but only with location context: "in Austin", "Charlotte, NC", "City: Raleigh"."""
        singles = _single_places()
        if not len(singles):
            return []
        out = []
        multi = dict(_bundled()).get(PLACE)
        for a, b, _key in singles.find(text, toks):
            if any(x <= a and b <= y for x, y, _r in already):
                continue
            before, after = text[max(0, a - 28): a], text[b: b + 40]
            comma = _PLACE_AFTER_COMMA.match(after)
            hit = False
            if comma:  # "Charlotte, NC" / "Austin, Texas"
                if comma.group("code"):
                    hit = True
                else:
                    word = comma.group("word")
                    hit = bool(singles.find(word) or (multi and multi.find(text[b + comma.start("word"): b + comma.start("word") + 40])))
            if not hit and _PLACE_BEFORE.search(before):
                hit = bool(comma) or not _NEXT_CAP_WORD.match(after)  # "in Austin" yes, "in Austin Smith" no
            if hit:
                out.append((a, b, PLACE))
        return out
