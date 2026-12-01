"""High-recall person-name detection.

Signals, strongest first (all combined, then expanded by neighbour chaining):

* dict   - capitalized token found in the bundled international first/last name lists
* ner    - spaCy PERSON entities (supplied by the caller)
* cue    - capitalized tokens after greetings, titles, labels ("Name:", "From:") and sign-offs
* known  - tokens already detected elsewhere in the same document (or in an email/LinkedIn handle)
* pair   - ambiguous dictionary words ("Mark", "Baker") next to another capitalized name word
* chain  - the capitalized word right after (and, within a sentence, right before) a detected name
"""

from __future__ import annotations

import re
import unicodedata
from dataclasses import dataclass
from functools import lru_cache
from pathlib import Path

from ..models import NAME, Span

DATA_DIR = Path(__file__).resolve().parent.parent / "data"

_L = r"(?:[^\W\d_]|[\u0300-\u036f])"
TOKEN_RE = re.compile(rf"{_L}+(?:['\u2019\-]{_L}+)*")
_WS = " \t\u00a0"

# --------------------------------------------------------------------------- word lists


def _fold(s: str) -> str:
    return unicodedata.normalize("NFC", s).casefold()


def strip_accents(s: str) -> str:
    return "".join(c for c in unicodedata.normalize("NFKD", s) if not unicodedata.combining(c))


@lru_cache(maxsize=None)
def _load(fname: str) -> frozenset[str]:
    path = DATA_DIR / fname
    if not path.exists():
        return frozenset()
    return frozenset(ln for ln in path.read_text(encoding="utf-8").splitlines() if ln)


def first_names() -> frozenset[str]:
    return _load("first_names.txt")


def last_names() -> frozenset[str]:
    return _load("last_names.txt")


def ambiguous() -> frozenset[str]:
    return _load("ambiguous.txt")


@lru_cache(maxsize=1)
def all_names() -> frozenset[str]:
    return first_names() | last_names()


_WEEKDAYS = "monday tuesday wednesday thursday friday saturday sunday".split()
_MONTHS = "january february march april may june july august september october november december".split()

# Ordinary words that must never be treated as names by themselves.
NOT_NAMES = frozenset(
    _WEEKDAYS + _MONTHS
    + """
    cisco webex microsoft google amazon apple zoom slack linkedin facebook twitter github gitlab python java
    javascript docker kubernetes linux windows oracle salesforce
    team all everyone everybody folks there guys friends colleagues hiring recruiter recruiting department company
    inc llc ltd corp corporation university college school institute group systems solutions services technologies
    technology consulting manager director engineer president officer analyst developer associate assistant senior
    junior lead intern vice chief executive specialist administrator coordinator consultant representative
    software hardware network support operations sales marketing finance engineering product project program
    summary experience education skills objective projects certifications awards publications languages profile
    resume curriculum vitae page table figure appendix section chapter agenda notes slide slides
    united states america canada england london paris berlin
    email phone tel telephone fax mobile cell address website web url github location title date subject re fw fwd
    organization role position status comments description details info information number id ref reference
    """.split()
)

# Function words that must not be pulled into a name (or seed a "pair").
FUNCTION_WORDS = frozenset(
    """
    the and for with from this that these those are was were but not you your our all any who what when where why
    how its his her him she they them their then than there here have has had been being into onto upon over under
    also just only very each both such some more most other about after before between through during while
    because though although until since per via or nor yet so if as at by in of on to up is it be do does did am an
    a no yes
    """.split()
)

CUE_WORDS = frozenset(
    """
    dear hi hello hey hola bonjour ciao thanks thank cheers attn attention mr mrs ms miss mx dr prof professor sir
    madam madame mme herr frau regards sincerely best respectfully cordially name names from cc bcc by author
    """.split()
)

PARTICLES = frozenset(
    "van von der den de del della di da dos das du la le el al bin ibn ben bint ter ten op".split()
)

try:  # spaCy's English stop words are a decent "not a name" signal for chaining.
    from spacy.lang.en.stop_words import STOP_WORDS as _SPACY_STOP
except Exception:  # pragma: no cover - spaCy is a hard dependency, this is belt and braces
    _SPACY_STOP = frozenset()

NO_CHAIN = frozenset(_SPACY_STOP) | NOT_NAMES | CUE_WORDS | FUNCTION_WORDS
CUE_BLOCK = NOT_NAMES | FUNCTION_WORDS | CUE_WORDS

# --------------------------------------------------------------------------- cues

_NAME_TOKENS_AFTER = 3

GREET_RE = re.compile(
    r"(?i)\b(?:dear|hi|hello|hey|hola|bonjour|ciao|thanks|thank you|cheers|attn|attention|mr|mrs|ms|miss|mx|dr|"
    r"prof|professor|sir|madam|madame|mme|herr|frau|se\u00f1or|senor|se\u00f1ora|senora)\b\.?[ \t,]*"
)
CLOSING_RE = re.compile(
    r"(?i)\b(?:best regards|kind regards|warm regards|regards|sincerely|yours sincerely|yours truly|"
    r"yours faithfully|best wishes|best|respectfully|cordially|with thanks|many thanks)\b"
    r"[ \t]*(?:,[ \t]*|[,!.]?[ \t]*\n[ \t]*)"
)
LABEL_RE = re.compile(
    r"(?i)\b(?:full name|first name|last name|surname|name|names|contact person|contact|from|to|cc|bcc|by|author|"
    r"prepared by|reported by|submitted by|requested by|created by|updated by|owner|manager|presenter|speaker|"
    r"candidate|applicant|employee|customer|client|attendees|attendee|participants?|assigned to|recipient|"
    r"sender|signed|signature|references?|referee|poc|point of contact)\b[ \t]*:[ \t]*"
)
_LIST_SEP_RE = re.compile(r"(?i)[ \t]*(?:,|;|&|\band\b)[ \t]*")

# --------------------------------------------------------------------------- tokens


@dataclass
class Tok:
    s: int
    e: int
    text: str
    cap: bool
    keys: tuple[str, ...]
    parts: tuple[str, ...]

    @property
    def key(self) -> str:
        return self.keys[0]


def _is_cap(t: str) -> bool:
    head, sep, rest = t.partition("-")
    if sep and rest and head.casefold() in PARTICLES:  # "al-Hassan", "van-Dijk"
        t = rest
    c = t[0]
    if c.isupper():
        return True
    return c.isalpha() and not c.islower()  # uncased scripts (CJK, Arabic, ...)


def _make_tok(m: re.Match) -> Tok:
    s, e, text = m.start(), m.end(), m.group(0)
    for suffix in ("'s", "\u2019s"):  # possessive: "Jane's" -> "Jane"
        if text.lower().endswith(suffix) and len(text) > 3:
            text = text[: -len(suffix)]
            e -= len(suffix)
            break
    f = _fold(text)
    keys = {f, strip_accents(f), f.replace("'", "").replace("\u2019", "")}
    parts = tuple(p for p in re.split(r"['\u2019\-]", f) if p)
    return Tok(s, e, text, _is_cap(text), tuple(dict.fromkeys(keys)), parts)


def tokenize(text: str) -> list[Tok]:
    return [_make_tok(m) for m in TOKEN_RE.finditer(text)]


def name_keys(text: str) -> set[str]:
    """Casefolded and accent-stripped keys for every word in ``text`` (used for 'known' names)."""
    out: set[str] = set()
    for t in tokenize(text):
        out.update(t.keys)
    return out


# --------------------------------------------------------------------------- detection


def _in_dict(tok: Tok) -> bool:
    names = all_names()
    if any(k in names for k in tok.keys):
        return True
    if len(tok.parts) > 1:
        words = [p for p in tok.parts if p not in PARTICLES]
        return bool(words) and all(len(p) >= 2 and p in names for p in words) and any(len(p) >= 3 for p in words)
    return False


def _is_ambiguous(tok: Tok) -> bool:
    amb = ambiguous()
    if any(k in amb for k in tok.keys):
        return True
    return len(tok.parts) > 1 and any(p in amb for p in tok.parts)


def _blocked(tok: Tok, blocked: list[tuple[int, int]]) -> bool:
    return any(tok.s < b and tok.e > a for a, b in blocked)


def find_names(
    text: str,
    known: frozenset[str] = frozenset(),
    ner_ranges: list[tuple[int, int, int]] | None = None,
    blocked: list[tuple[int, int]] | None = None,
    aggressive: bool = False,
    trace: list | None = None,
) -> list[Span]:
    """Detect person names.

    ``ner_ranges`` are (start, end, model_index) PERSON entities. A NER hit is trusted when it is
    corroborated (a dictionary word inside it, or two models agree) - or always when ``aggressive``.
    ``trace``, if given, receives ``(keys, reasons, text)`` for every seeded token so callers can learn names.
    """
    blocked = blocked or []
    toks = [t for t in tokenize(text) if not _blocked(t, blocked)]
    n = len(toks)
    if n == 0:
        return []

    def gap_ok(i: int, j: int) -> bool:
        """tokens i and j (j == i + 1) sit on the same line, separated by plain whitespace (or an initial's dot)."""
        a, b = toks[i], toks[j]
        gap = text[a.e: b.s]
        if gap and all(c in _WS for c in gap):
            return True
        return len(a.text) == 1 and a.cap and re.fullmatch(rf"\.[{_WS}]+", gap) is not None

    def pair_gap_ok(i: int, j: int) -> bool:
        """like gap_ok, but also accepts "SMITH, JOHN" style 'Last, First' separation."""
        a, b = toks[i], toks[j]
        return gap_ok(i, j) or re.fullmatch(rf",[{_WS}]+", text[a.e: b.s]) is not None

    def sentence_start(i: int) -> bool:
        prefix = text[: toks[i].s].rstrip(_WS)
        return prefix == "" or prefix[-1] in ".!?:;\n\u2022\u00b7*\u25aa|"

    reasons: dict[int, set[str]] = {}

    def seed(i: int, why: str) -> None:
        reasons.setdefault(i, set()).add(why)

    # 1. dictionary seeds -----------------------------------------------------
    amb_idx: list[int] = []
    for i, t in enumerate(toks):
        if not t.cap or len(t.text) < 3 or any(k in NOT_NAMES for k in t.keys):
            continue
        if not _in_dict(t):
            continue
        shouting = len(t.text) > 1 and t.text.isupper()  # "API", "JSON": acronym or SHOUTED name
        if _is_ambiguous(t) or t.key in NO_CHAIN or shouting:
            amb_idx.append(i)
        else:
            seed(i, "dict")

    # 2. NER seeds (corroborated only, to keep tech jargon like "Claude Code" or "Skill" out) -----
    for a, b, _model in ner_ranges or []:
        inside = [i for i, t in enumerate(toks) if t.s >= a and t.e <= b and t.cap and len(t.text) >= 2]
        agreed = len({m for x, y, m in (ner_ranges or []) if x < b and a < y}) >= 2
        corroborated = aggressive or agreed or any(_in_dict(toks[i]) for i in inside)
        if not corroborated:
            continue
        for i in inside:
            t = toks[i]
            if t.key not in NO_CHAIN and not any(k in NOT_NAMES for k in t.keys):
                seed(i, "ner")

    # 3. cue seeds ------------------------------------------------------------
    def first_tok_at(pos: int) -> int | None:
        for i, t in enumerate(toks):
            if t.s >= pos:
                return i
        return None

    def take_names(start_pos: int, allow_list: bool) -> None:
        """Seed up to 3 capitalized tokens right after a cue; with ``allow_list`` also "A B, C D; E F"."""
        i = first_tok_at(start_pos)
        if i is None or text[start_pos: toks[i].s].strip(_WS + ",:-\u2013\n"):
            return
        for _ in range(8 if allow_list else 1):
            taken, last = 0, i
            while i < n and taken < _NAME_TOKENS_AFTER:
                t = toks[i]
                if not t.cap or any(k in CUE_BLOCK for k in t.keys):
                    break
                seed(i, "cue")
                taken += 1
                last = i
                i += 1
                if not (i < n and gap_ok(last, i)):
                    break
            if taken == 0 or not allow_list or i >= n:
                return
            if not _LIST_SEP_RE.fullmatch(text[toks[last].e: toks[i].s]):
                return

    for m in GREET_RE.finditer(text):
        take_names(m.end(), allow_list=False)
    for m in CLOSING_RE.finditer(text):
        take_names(m.end(), allow_list=False)
    for m in LABEL_RE.finditer(text):
        take_names(m.end(), allow_list=True)

    # 4. known names from elsewhere in the document -------------------------
    if known:
        for i, t in enumerate(toks):
            if not any(k in known for k in t.keys) or any(k in NOT_NAMES for k in t.keys):
                continue
            if t.key in NO_CHAIN and (not t.cap or sentence_start(i)):
                continue  # e.g. a known "Will" at the start of "Will you come?"
            if t.cap or (len(t.text) >= 4 and _in_dict(t) and not _is_ambiguous(t)):
                seed(i, "known")

    # 5. ambiguous dictionary words next to another name-like word ------------
    seeded = set(reasons)
    for i in amb_idx:
        if i in seeded:
            continue
        t = toks[i]
        if t.key in FUNCTION_WORDS or t.key in CUE_WORDS or any(k in NOT_NAMES for k in t.keys):
            continue
        for j in (i - 1, i + 1):
            if 0 <= j < n and pair_gap_ok(min(i, j), max(i, j)) and toks[j].cap:
                u = toks[j]
                if j in seeded or (
                    _in_dict(u) and u.key not in FUNCTION_WORDS and u.key not in CUE_WORDS and len(u.text) >= 3
                ):
                    seed(i, "pair")
                    break
        else:
            if aggressive and not sentence_start(i):
                seed(i, "aggressive")

    # 6. chaining: capitalized neighbour of a detected name -------------------
    def chainable(u: Tok) -> bool:
        if not u.cap or any(k in NO_CHAIN for k in u.keys):
            return False
        if len(u.text) == 1:  # only a middle initial such as "Q."
            return text[u.e: u.e + 1] == "."
        return True

    for i in sorted(reasons):
        j = i + 1
        if j < n and j not in reasons and gap_ok(i, j) and chainable(toks[j]):
            seed(j, "chain")
        j = i - 1
        if j >= 0 and j not in reasons and gap_ok(j, i) and chainable(toks[j]):
            u = toks[j]
            # "Yesterday John": do not swallow a sentence-initial common word
            if len(u.text) == 1 or not sentence_start(j) or _in_dict(u):
                seed(j, "chain")

    # 7. particles before a name word ("van der Berg", "de la Cruz") ------------
    for i, t in enumerate(toks):
        if i in reasons or t.key not in PARTICLES:
            continue
        j = i
        while j < n and toks[j].key in PARTICLES and j not in reasons:
            if j + 1 < n and gap_ok(j, j + 1):
                j += 1
            else:
                break
        if j in reasons and j != i and all(toks[k].key in PARTICLES for k in range(i, j)):
            for k in range(i, j):
                seed(k, "particle")

    if not reasons:
        return []
    if trace is not None:
        trace.extend((toks[i].keys, set(r), toks[i].text) for i, r in reasons.items())

    # 8. merge adjacent seeded tokens into spans ------------------------------
    spans: list[Span] = []
    order = sorted(reasons)
    run_start = prev = order[0]
    for idx in order[1:] + [None]:
        if idx is not None and idx == prev + 1 and gap_ok(prev, idx):
            prev = idx
            continue
        why = sorted({r for k in range(run_start, prev + 1) for r in reasons.get(k, ())})
        spans.append(Span(toks[run_start].s, toks[prev].e, NAME, "name:" + "+".join(why)))
        if idx is not None:
            run_start = prev = idx
    return spans
