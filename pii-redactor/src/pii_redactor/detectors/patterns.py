"""Regex detectors for emails, phone numbers and LinkedIn references.

Tuned for recall: a few false positives are preferred over leaked PII.
"""

from __future__ import annotations

import re

from ..models import EMAIL, LINKEDIN, PHONE, Span

# ---------------------------------------------------------------- email

_LOCAL = r"[\w%+\-]+(?:[.'\u2019][\w%+\-]+)*"

EMAIL_RE = re.compile(
    rf"(?<![\w.%+\-]){_LOCAL}@(?:[\w\-]+\.)+[^\W\d_]{{2,}}",
)

# "john [at] example [dot] com", "john (at) example.com", "john at example dot com"
EMAIL_OBFUSCATED_RE = re.compile(
    r"""(?ix)
    (?<![\w.%+\-])
    [\w%+\-]+(?:\.[\w%+\-]+)*
    (?:
        \s*[\[\(\{<]\s*at\s*[\]\)\}>]\s*
      | \s+at\s+(?=[\w\-]+\s*(?:[\[\(\{<]\s*dot\s*[\]\)\}>]|\s+dot\s+))
    )
    [\w\-]+
    (?:
        (?:\s*[\[\(\{<]\s*dot\s*[\]\)\}>]\s*|\s+dot\s+|\.)
        [\w\-]+
    )+
    """
)

# ---------------------------------------------------------------- LinkedIn

LINKEDIN_URL_RE = re.compile(
    r"(?i)(?<![\w@])(?:https?://)?(?:[a-z0-9\-]+\.)?linkedin\.com/[^\s<>\"'()\[\]{}|\\^`,;]+"
    r"|(?<![\w@.])(?:https?://)?lnkd\.in/[^\s<>\"'()\[\]{}|\\^`,;]+"
)

# "LinkedIn: johnsmith", "LinkedIn profile - jane-doe-123"
LINKEDIN_LABEL_RE = re.compile(
    r"(?i)\blinked\s?in\b(?:\s+(?:profile|url|handle|id|page|link|account|username))?\s*[:=\-\u2013]\s*"
    r"(?:https?://\S+|@?([\w\-%.]{3,}))"
)

# bare "in/johnsmith-123"
LINKEDIN_BARE_RE = re.compile(r"(?i)(?<![\w/.])in/([a-z0-9][a-z0-9\-_%]{4,})/?")

_LABEL_VALUE_STOP = {
    "yes", "none", "n/a", "available", "upon", "request", "profile", "url", "link", "and", "the",
    "not", "provided", "below", "above", "see", "attached", "tbd", "pending",
}

# ---------------------------------------------------------------- phone

PHONE_RE = re.compile(
    r"""(?x)
    (?<![\w\-.@])
    (?:
        \+\s?\d{1,3}(?:[\s.\-]?\(?\d{1,5}\)?){2,6}               # +1 (555) 123-4567, +44 20 7946 0958
      | 1[\s.\-]\(?\d{3}\)?[\s.\-]\d{3}[\s.\-]\d{4}               # 1-800-555-0199
      | \(\d{2,5}\)[\s.\-]?\d{2,5}(?:[\s.\-]\d{2,5}){0,3}         # (555) 123-4567, (020) 7946 0958
      | (?:00\d{1,3}[\s.\-])?\d{2,5}(?:[\s.\-]\d{2,5}){2,4}       # 555-123-4567, 555 123 4567, 06 12 34 56 78
      | \d{3}-\d{4}                                               # 555-1234
      | \d{10,15}                                                 # 5551234567
    )
    (?:[ \t]*(?:ext\.?|extension|x|\#)[ \t]*\d{1,6})?
    (?!\d)
    """
)

_DATE_LIKE = re.compile(
    r"^(?:(?:19|20)\d{2}[\s.\-]\d{1,2}[\s.\-]\d{1,2}|\d{1,2}[\s.\-]\d{1,2}[\s.\-](?:19|20)\d{2})$"
)
_IP_LIKE = re.compile(r"^\d{1,3}(?:\.\d{1,3}){3}$")
_YEAR = re.compile(r"^(?:19|20)\d{2}$")


def _valid_phone(raw: str) -> bool:
    main = re.split(r"(?i)[ \t]*(?:ext\.?|extension|x|#)[ \t]*\d{1,6}$", raw)[0].strip()
    digits = re.sub(r"\D", "", main)
    if not 7 <= len(digits) <= 15:
        return False
    if _DATE_LIKE.match(main) or _IP_LIKE.match(main):
        return False
    groups = re.split(r"[\s.\-]+", main)
    if len(groups) >= 2 and all(_YEAR.match(g) for g in groups):  # "2018 2019 2020"
        return False
    return True


# ---------------------------------------------------------------- public API


def _trim(text: str, start: int, end: int) -> int:
    while end > start and text[end - 1] in ".,;:!?":
        end -= 1
    return end


def find_emails(text: str) -> list[Span]:
    spans = [Span(m.start(), m.end(), EMAIL, "regex:email") for m in EMAIL_RE.finditer(text)]
    spans += [Span(m.start(), m.end(), EMAIL, "regex:email-obfuscated") for m in EMAIL_OBFUSCATED_RE.finditer(text)]
    return spans


def find_linkedin(text: str) -> list[Span]:
    spans: list[Span] = []
    for m in LINKEDIN_URL_RE.finditer(text):
        spans.append(Span(m.start(), _trim(text, m.start(), m.end()), LINKEDIN, "regex:linkedin-url"))
    for m in LINKEDIN_LABEL_RE.finditer(text):
        if m.group(1):
            if m.group(1).lower() in _LABEL_VALUE_STOP:
                continue
            spans.append(Span(m.start(1), m.end(1), LINKEDIN, "regex:linkedin-label"))
        else:
            url = re.search(r"(?i)https?://\S+", m.group(0))
            if url:
                a = m.start() + url.start()
                spans.append(Span(a, _trim(text, a, m.start() + url.end()), LINKEDIN, "regex:linkedin-label"))
    for m in LINKEDIN_BARE_RE.finditer(text):
        handle = m.group(1)
        near = text[max(0, m.start() - 40): m.start()].lower()
        if re.search(r"[\-0-9%]", handle) or "linkedin" in near:
            spans.append(Span(m.start(), m.end(), LINKEDIN, "regex:linkedin-bare"))
    return spans


def find_phones(text: str) -> list[Span]:
    spans = []
    for m in PHONE_RE.finditer(text):
        if _valid_phone(m.group(0)):
            spans.append(Span(m.start(), m.end(), PHONE, "regex:phone"))
    return spans


def find_all(text: str) -> list[Span]:
    return find_linkedin(text) + find_emails(text) + find_phones(text)
