from pii_anonymizer.engine import merge_spans, anonymize_text
from pii_anonymizer.extractors.base import replace_in_segments
from pii_anonymizer.models import EMAIL, NAME, PHONE, Span


def test_merge_prefers_priority_then_length():
    spans = [Span(0, 10, NAME, "n"), Span(2, 8, EMAIL, "e"), Span(20, 25, PHONE, "p")]
    merged = merge_spans(spans)
    assert [(s.category, s.start, s.end) for s in merged] == [(EMAIL, 2, 8), (PHONE, 20, 25)]


def test_anonymize_text_applies_placeholders_right_to_left():
    text = "a john b 555"
    spans = [Span(2, 6, NAME, "n"), Span(9, 12, PHONE, "p")]
    assert anonymize_text(text, spans) == "a [NAME] b [PHONE]"


def test_replace_in_segments_keeps_runs_and_puts_placeholder_once():
    segs = ["Hi Jo", "hn Sm", "ith!"]
    out = replace_in_segments(segs, [True, True, True], [Span(3, 13, NAME, "n")], lambda s: s.placeholder)
    assert out == ["Hi [NAME]", "", "!"]
    assert "".join(out) == "Hi [NAME]!"


def test_replace_in_segments_skips_non_editable_segments():
    segs = ["Call ", "\t", "555"]
    out = replace_in_segments(segs, [True, False, True], [Span(5, 9, PHONE, "p")], lambda s: s.placeholder)
    assert out[1] == "\t" and "[PHONE]" in "".join(out)
