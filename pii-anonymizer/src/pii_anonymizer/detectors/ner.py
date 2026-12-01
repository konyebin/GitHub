"""Optional spaCy NER backend (fully local; models are installed once, no network at runtime)."""

from __future__ import annotations

import sys
import unicodedata
from typing import Iterable

# English model for strong PERSON recall plus a multilingual model for international names.
MODEL_NAMES = ("en_core_web_md", "xx_ent_wiki_sm")
PERSON_LABELS = {"PERSON", "PER"}
# Non-person entities that make a capitalized phrase "not a name" (English model only; the multilingual one is noisy).
PLACE_LABELS = {"GPE", "LOC", "FAC"}
OTHER_LABELS = {"ORG", "FAC", "GPE", "LOC", "PRODUCT", "EVENT", "WORK_OF_ART"}

_MAX_LENGTH = 2_000_000
_NOISE_CATEGORIES = {"Cf", "So", "Sk", "Co", "Cc", "Zl", "Zp"}
_NOISE_CHARS = set("\u2022\u00b7\u25aa\u25e6\u2023\u2043\u25cf\u25cb\u25a0\u25a1\u2013\u2014|")


def clean_for_model(line: str) -> str:
    """Blank out bullets, zero-width characters and other symbols (same length, so offsets stay valid).

    PDFs put "\u25cf\u200b" in front of every bullet; to the models that glyph plus the first word looks like a
    name, and two models agreeing on it used to get "Uncovered" and "Consistently" anonymized.
    """
    if line.isascii():
        return line
    return "".join(" " if (c in _NOISE_CHARS or unicodedata.category(c) in _NOISE_CATEGORIES) else c for c in line)


class NerBackend:
    def __init__(self, model_names: Iterable[str] = MODEL_NAMES):
        self._pipelines = []
        try:
            import spacy
        except ImportError:  # pragma: no cover
            print("pii-anonymizer: spaCy not installed; name detection falls back to dictionary only.", file=sys.stderr)
            return
        for name in model_names:
            try:
                nlp = spacy.load(
                    name,
                    disable=["tagger", "parser", "attribute_ruler", "lemmatizer", "senter", "morphologizer"],
                )
            except Exception as exc:  # model missing or incompatible
                print(f"pii-anonymizer: could not load spaCy model '{name}' ({exc.__class__.__name__}); skipping.", file=sys.stderr)
                continue
            nlp.max_length = _MAX_LENGTH
            self._pipelines.append(nlp)

    @property
    def available(self) -> bool:
        return bool(self._pipelines)

    def person_ranges(self, texts: list[str]) -> dict[str, list[tuple[int, int, int]]]:
        return {t: p for t, (p, _o) in self.ranges(texts).items()}

    def ranges(self, texts: list[str]) -> dict[str, tuple[list[tuple[int, int, int]], list[tuple[int, int, str]]]]:
        """Map each distinct text to ``(person_ranges, other_ranges)``.

        ``person_ranges`` are ``(start, end, model_index)``; ``other_ranges`` are organizations, places and
        products as ``(start, end, label)``. NER runs line by line so an entity can never span a newline
        (forms and tables put unrelated words on adjacent lines, which otherwise get glued into one "person").
        """
        out = {t: ([], []) for t in texts}
        if not self._pipelines:
            return out
        persons: dict[str, list[tuple[int, int, int]]] = {}
        others: dict[str, list[tuple[int, int, str]]] = {}
        for text in out:
            for line in text.split("\n"):
                if line.strip():
                    persons.setdefault(line, [])
                    others.setdefault(line, [])
        todo = list(persons)
        for model_idx, nlp in enumerate(self._pipelines):
            for line, doc in zip(todo, nlp.pipe([clean_for_model(x) for x in todo], batch_size=64)):
                for ent in doc.ents:
                    if any(ch.isdigit() for ch in ent.text):
                        continue
                    if ent.label_ in PERSON_LABELS:
                        persons[line].append((ent.start_char, ent.end_char, model_idx))
                    elif model_idx == 0 and ent.label_ in OTHER_LABELS:
                        others[line].append((ent.start_char, ent.end_char, ent.label_))
        for text in out:
            offset = 0
            for line in text.split("\n"):
                for a, b, m in persons.get(line, ()):
                    out[text][0].append((offset + a, offset + b, m))
                for a, b, label in others.get(line, ()):
                    out[text][1].append((offset + a, offset + b, label))
                offset += len(line) + 1
        return out
