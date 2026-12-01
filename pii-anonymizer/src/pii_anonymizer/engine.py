"""Detection engine: runs every detector, merges overlaps, and applies placeholders."""

from __future__ import annotations

import copy
import re
from dataclasses import dataclass, field, replace
from typing import Iterable

from .detectors import names, patterns
from .detectors.ner import PLACE_LABELS, NerBackend
from . import policy as pol
from .naming import label, normalize_name
from .models import EMAIL, LINKEDIN, NAME, PRIORITY, Omission, Span

_GENERIC_MAILBOXES = {
    "info", "support", "sales", "admin", "noreply", "contact", "hello", "team", "office", "billing", "help",
    "service", "services", "mail", "email", "careers", "jobs", "hr", "press", "media", "webmaster",
}


@dataclass
class Context:
    """Document-level knowledge shared by every text unit of one file."""

    known: frozenset[str] = frozenset()
    ner: dict[str, list[tuple[int, int, int]]] = field(default_factory=dict)
    other: dict[str, list[tuple[int, int, str]]] = field(default_factory=dict)  # NER orgs / places / products
    cores: pol.PhraseSet = field(default_factory=pol.PhraseSet)  # short forms of orgs seen in this document


def merge_spans(spans: Iterable[Span]) -> list[Span]:
    """Resolve overlaps: category priority first, then the longer span, then the earlier one."""
    accepted: list[Span] = []
    for sp in sorted(spans, key=lambda s: (PRIORITY[s.category], -(s.end - s.start), s.start)):
        if sp.end <= sp.start:
            continue
        if any(sp.start < a.end and a.start < sp.end for a in accepted):
            continue
        accepted.append(sp)
    return sorted(accepted, key=lambda s: s.start)


def anonymize_text(text: str, spans: list[Span]) -> str:
    for sp in sorted(spans, key=lambda s: s.start, reverse=True):
        text = text[: sp.start] + sp.placeholder + text[sp.end:]
    return text


class Engine:
    def __init__(self, use_ner: bool = True, aggressive_names: bool = False, policy: pol.Policy | None = None):
        self.aggressive = aggressive_names
        self._ner = NerBackend() if use_ner else None
        self.policy = policy or pol.Policy()
        self.linker = None  # optional linking.CandidateLinker: names shared with another file become [CANDIDATE N]

    def with_policy(self, policy: pol.Policy) -> "Engine":
        """Same loaded models, different rules (cheap: no models are reloaded)."""
        clone = copy.copy(self)
        clone.policy = policy
        return clone

    def with_linker(self, linker) -> "Engine":
        """Same models and rules, a different (or no) candidate linker."""
        clone = copy.copy(self)
        clone.linker = linker
        return clone

    def relabel(self, text: str, spans: list[Span], owner: int | None = None) -> list[Span]:
        """Give NAME spans that belong to a linked candidate the placeholder ``[CANDIDATE N]``.

        ``owner`` is the candidate the text is about (their resume, or their row in a spreadsheet): a span made only of
        words of that candidate's name (a bare "Jane") is theirs too. Without an owner only full names are relabelled, so
        "Jane" on the row of a different Jane stays with that row's candidate.
        """
        if self.linker is None or not self.linker.active:
            return spans
        parts = self.linker.parts_of(owner) if owner is not None else set()
        out = []
        for sp in spans:
            lab = None
            if sp.category == NAME and not sp.label:
                piece = text[sp.start: sp.end]
                lab = self.linker.label_for(piece) or self.linker.recruiter_label(piece)
                if lab is None and parts:
                    words = normalize_name(piece).split()
                    if words and all(w in parts for w in words):
                        lab = label(owner)
            out.append(replace(sp, label=lab) if lab else sp)
        return out

    def owner_words(self, text: str, spans: list[Span], owner: int) -> list[Span]:
        """Add spans for capitalized whole words of the owner's name that the detector did not flag (a short cell like
        "Jane was great" on Jane Doe's row)."""
        if self.linker is None or not self.linker.active:
            return spans
        parts = self.linker.parts_of(owner)
        extra = []
        for m in re.finditer(r"[^\W\d_]+", text):
            word = m.group()
            if word[:1].isupper() and normalize_name(word) in parts and not any(
                m.start() < s.end and s.start < m.end() for s in spans
            ):
                extra.append(Span(m.start(), m.end(), NAME, "owner-name"))
        return sorted(spans + extra, key=lambda s: s.start) if extra else spans

    # ------------------------------------------------------------------ context

    def prepare(self, texts: Iterable[str], extra_names: Iterable[str] = ()) -> Context:
        """Pass 1 over a whole document: NER cache plus names learned from the document itself.

        Only well-evidenced names are learned (dictionary hit, cue such as "Name:", or an email /
        LinkedIn handle), so a stray NER false positive never snowballs across the document.
        """
        distinct = list(dict.fromkeys(texts))
        ctx = Context()
        if self._ner:
            for text, (person, other) in self._ner.ranges(distinct).items():
                ctx.ner[text], ctx.other[text] = person, other
        if self.policy.exclusions:
            # "Eastern Carolina University" earlier in the file also covers a later bare "Eastern Carolina".
            for text in distinct:
                for a, b, _reason in self.policy.scan(text).vetoes:
                    core = pol.org_core(text[a:b])
                    if core:
                        ctx.cores.add(core)
        known: set[str] = set()
        for extra in extra_names:
            known |= self._learnable(extra)
        names_all = names.all_names()
        for text in distinct:
            trace: list = []
            spans = self._detect(text, ctx, trace)[0]
            for keys, reasons, word in trace:
                if not reasons & {"dict", "cue", "pair"}:
                    continue
                if len(word) > 1 and word.isupper() and "cue" not in reasons:
                    continue  # acronyms like JSON/API are not worth learning
                if any(k in names.NO_CHAIN or k in names.NOT_NAMES for k in keys):
                    continue
                if "cue" in reasons or any(k in names_all for k in keys):
                    known.update(keys)
            for sp in spans:
                if sp.category in (EMAIL, LINKEDIN):
                    known |= self._learnable_from_handle(text[sp.start: sp.end])
        ctx.known = frozenset(known)
        return ctx

    @staticmethod
    def _learnable(value: str) -> set[str]:
        out: set[str] = set()
        for tok in names.tokenize(value):
            if len(tok.text) >= 3 and not any(k in names.NO_CHAIN for k in tok.keys):
                out.update(tok.keys)
        return out

    @staticmethod
    def _learnable_from_handle(value: str) -> set[str]:
        """'jane.doe@x.com' or 'linkedin.com/in/jane-doe-12' -> {'jane', 'doe'} (only real name words)."""
        if "@" in value:
            local = value.split("@")[0]
        elif "/" in value:
            local = value.rstrip("/").rsplit("/", 1)[-1]
        else:
            local = value
        out: set[str] = set()
        for part in re.split(r"[^A-Za-z\u00c0-\u024f]+", local):
            f = names._fold(part)
            if len(f) >= 3 and f not in _GENERIC_MAILBOXES and f in names.all_names() and f not in names.NOT_NAMES:
                out.add(f)
                out.add(names.strip_accents(f))
        return out

    # ------------------------------------------------------------------ detection

    def detect(self, text: str, ctx: Context | None = None) -> list[Span]:
        return self._detect(text, ctx or Context(), None)[0]

    def detect_full(self, text: str, ctx: Context | None = None) -> tuple[list[Span], list[Omission]]:
        """Spans to anonymize plus the things deliberately left alone (and why)."""
        return self._detect(text, ctx or Context(), None)

    def _detect(self, text: str, ctx: Context, trace: list | None) -> tuple[list[Span], list[Omission]]:
        if not text or not text.strip():
            return [], []
        pattern_spans = patterns.find_all(text)
        pattern_ranges = [(s.start, s.end) for s in pattern_spans]
        ner_ranges, other = ctx.ner.get(text), ctx.other.get(text)
        if ner_ranges is None and self._ner:
            (ner_ranges, other), = self._ner.ranges([text]).values()
        ner_ranges = ner_ranges or []

        scan = self.policy.scan(text)
        force = scan.force
        vetoes = list(scan.vetoes)
        if self.policy.exclusions and len(ctx.cores):
            vetoes += [(a, b, pol.SHAPE) for a, b, _k in ctx.cores.find(text)]
        if self.policy.exclusions:
            for a, b, label in other or []:
                if not any(a < y and x < b for x, y, _m in ner_ranges):  # the model also says "person": keep going
                    vetoes.append((a, b, pol.NER_PLACE if label in PLACE_LABELS else pol.NER_ORG))
        # an explicit "always anonymize" phrase beats every exclusion and the allowlist
        vetoes = [v for v in vetoes if not any(v[0] < f[1] and f[0] < v[1] for f in force)]
        allow = [r for r in scan.allow if not any(r[0] < f[1] and f[0] < r[1] for f in force)]

        omitted: list[Omission] = []
        kept_patterns: list[Span] = []
        for sp in pattern_spans:
            if any(a <= sp.start and sp.end <= b for a, b in allow):
                omitted.append(Omission(sp.start, sp.end, sp.category, pol.ALLOWLIST))
            else:
                kept_patterns.append(sp)

        held = [(a, b, pol.ALLOWLIST) for a, b in allow] + vetoes
        school_text = pol.education_context(text)

        def run_names(blocked: list[tuple[int, int]], tr: list | None) -> list[Span]:
            return names.find_names(
                text, known=ctx.known, ner_ranges=ner_ranges, blocked=blocked, aggressive=self.aggressive, trace=tr,
            )

        name_spans = run_names(pattern_ranges + [(a, b) for a, b, _ in held], trace)
        if held:
            # What would have been anonymized without the exclusions? Report it as "kept" so the user can overrule.
            for sp in run_names(pattern_ranges, None):
                hits = [h for h in held if sp.start < h[1] and h[0] < sp.end]
                if not hits:
                    continue
                allowed = any(h[2] == pol.ALLOWLIST for h in hits)
                only_org = all(h[2] == pol.NER_ORG for h in hits)
                only_place = all(h[2] == pol.NER_PLACE for h in hits)
                multiword = len(text[sp.start: sp.end].split()) >= 2
                has_dict = "dict" in sp.detector
                # Evidence from the document itself (a cue like "Dear X", or a name learned from an author field or
                # an email address) always wins. A full first+last dictionary name beats a model guess; a lone
                # dictionary word does not when it sits in an education context or the model calls it a place.
                strong = "cue" in sp.detector or "known" in sp.detector or (
                    has_dict and (
                        (only_org and (multiword or not school_text))
                        or (only_place and multiword)
                    )
                )
                if strong and not allowed:
                    # "Dear X" / "Name: X" is strong evidence, and so are real dictionary names: only a curated
                    # list or the allowlist may override those, never the language model's organization guess.
                    name_spans.append(sp)
                elif not any(x.start < sp.end and sp.start < x.end for x in name_spans):
                    omitted.append(Omission(sp.start, sp.end, sp.category, hits[0][2]))
        forced = [Span(a, b, cat, "forced") for a, b, cat in force]
        return self.relabel(text, merge_spans(kept_patterns + name_spans + forced)), omitted

    def anonymize(self, text: str, ctx: Context | None = None) -> str:
        return anonymize_text(text, self.detect(text, ctx))
