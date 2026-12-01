import pytest

from pii_anonymizer.detectors import patterns


def texts(spans, text):
    return sorted(text[s.start:s.end] for s in spans)


@pytest.mark.parametrize(
    "text,expected",
    [
        ("Mail jane.doe@example.com today", ["jane.doe@example.com"]),
        ("Reach o'brien+tag@sub.example.co.uk.", ["o'brien+tag@sub.example.co.uk"]),
        ("müller@bücher.de", ["müller@bücher.de"]),
        ("jane [at] example [dot] com", ["jane [at] example [dot] com"]),
        ("jane (at) example.com", ["jane (at) example.com"]),
        ("jane at example dot com", ["jane at example dot com"]),
        ("a@b.co and c@d.org", ["a@b.co", "c@d.org"]),
    ],
)
def test_emails(text, expected):
    assert texts(patterns.find_emails(text), text) == sorted(expected)


@pytest.mark.parametrize("text", ["meet me at home", "look at example.com", "at 5 pm"])
def test_email_no_false_positive(text):
    assert patterns.find_emails(text) == []


@pytest.mark.parametrize(
    "number",
    [
        "(555) 123-4567",
        "555-123-4567",
        "555.123.4567",
        "555 123 4567",
        "5551234567",
        "+1 555 123 4567",
        "+1 (555) 123-4567",
        "1-800-555-0199",
        "+44 20 7946 0958",
        "020 7946 0958",
        "+49 30 901820",
        "06 12 34 56 78",
        "555-1234",
        "(555) 123-4567 ext. 89",
        "555-123-4567 x12",
        "+234 802 123 4567",
        "0044 20 7946 0958",
    ],
)
def test_phones(number):
    text = f"Call {number} now"
    assert texts(patterns.find_phones(text), text) == [number]


@pytest.mark.parametrize(
    "text",
    [
        "Date 2024-10-28 here",
        "Range 2018 2019 2020",
        "IP 192.168.100.200 server",
        "Version 1.2.3.4",
        "Price $1,234,567.89",
        "Section 12.4 and 7",
        "Year 2024",
        "Order of 12 items",
    ],
)
def test_phone_no_false_positive(text):
    assert patterns.find_phones(text) == []


@pytest.mark.parametrize(
    "text,expected",
    [
        ("see https://www.linkedin.com/in/jane-doe-123/ for more", ["https://www.linkedin.com/in/jane-doe-123/"]),
        ("linkedin.com/in/janedoe.", ["linkedin.com/in/janedoe"]),
        ("https://uk.linkedin.com/pub/jane-doe/1/2/3", ["https://uk.linkedin.com/pub/jane-doe/1/2/3"]),
        ("linkedin.com/company/acme-corp", ["linkedin.com/company/acme-corp"]),
        ("short lnkd.in/abc123 link", ["lnkd.in/abc123"]),
        ("LinkedIn: janedoe99", ["janedoe99"]),
        ("LinkedIn profile - jane-doe", ["jane-doe"]),
        ("find me at in/jane-doe-5", ["in/jane-doe-5"]),
        ("Linkedin url: https://example.org/x", ["https://example.org/x"]),
    ],
)
def test_linkedin(text, expected):
    assert texts(patterns.find_linkedin(text), text) == sorted(expected)


@pytest.mark.parametrize("text", ["LinkedIn: yes", "logged in/out today", "I use LinkedIn daily", "www.linkedin.com"])
def test_linkedin_no_false_positive(text):
    assert patterns.find_linkedin(text) == []
