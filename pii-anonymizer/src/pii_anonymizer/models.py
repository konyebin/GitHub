"""Shared data types."""

from __future__ import annotations

from dataclasses import dataclass

EMAIL = "EMAIL"
PHONE = "PHONE"
LINKEDIN = "LINKEDIN"
NAME = "NAME"

PLACEHOLDERS = {
    EMAIL: "[EMAIL]",
    PHONE: "[PHONE]",
    LINKEDIN: "[LINKEDIN]",
    NAME: "[NAME]",
}

# Lower number wins when two detections overlap.
PRIORITY = {LINKEDIN: 0, EMAIL: 1, PHONE: 2, NAME: 3}


@dataclass(frozen=True)
class Span:
    """A detected PII range [start, end) in a text unit."""

    start: int
    end: int
    category: str
    detector: str
    label: str | None = None  # replaces the category placeholder, e.g. "[CANDIDATE 3]" (see ``linking``)

    @property
    def placeholder(self) -> str:
        return self.label or PLACEHOLDERS[self.category]


@dataclass
class Finding:
    """One anonymization, as shown in the report."""

    source: str
    output: str
    location: str
    category: str
    original: str
    placeholder: str
    detector: str  # for status "kept": why it was left alone (see policy.REASON_TEXT)
    status: str = "anonymized"  # "anonymized" | "kept" (detected but deliberately not anonymized)


@dataclass(frozen=True)
class Omission:
    """Something that looked like PII but was deliberately left alone (school, brand, allowlist ...)."""

    start: int
    end: int
    category: str
    reason: str
