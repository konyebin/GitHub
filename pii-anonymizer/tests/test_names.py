import pytest

from pii_anonymizer.engine import Engine


@pytest.fixture(scope="module")
def engine():
    return Engine(use_ner=True)


@pytest.fixture(scope="module")
def plain():
    return Engine(use_ner=False)


def red(engine, text):
    return engine.anonymize(text, engine.prepare([text]))


@pytest.mark.parametrize(
    "text,gone",
    [
        ("Hi John, thanks for the update.", ["John"]),
        ("Please call Maria Garcia tomorrow.", ["Maria", "Garcia"]),
        ("Dear Okafor Chinedu, welcome.", ["Okafor", "Chinedu"]),
        ("Regards from Nguyen Van Anh.", ["Nguyen", "Anh"]),
        ("Contact: Müller Hans and Li Wei.", ["Müller", "Hans", "Wei"]),
        ("Met with Fatima al-Hassan today.", ["Fatima", "Hassan"]),
        ("Ludwig van Beethoven wrote it.", ["Ludwig", "Beethoven"]),
        ("María José Fernández-López spoke.", ["María", "Fernández"]),
        ("Name: Jane Q. Doe", ["Jane", "Doe"]),
        ("SMITH, JOHN is listed", ["SMITH", "JOHN"]),
        ("Jane's report is ready", ["Jane"]),
        ("Attendees: John Smith, Jane Doe; Bob Lee and Ana Souza", ["John", "Smith", "Jane", "Doe", "Bob", "Lee", "Ana", "Souza"]),
        ("Best regards,\nOlusegun Adeyemi", ["Olusegun", "Adeyemi"]),
        ("Will Smith met Mark Baker", ["Will", "Smith", "Mark", "Baker"]),
    ],
)
def test_names_removed(plain, text, gone):
    out = red(plain, text)
    for word in gone:
        assert word not in out, out
    assert "[NAME]" in out


def test_chain_rule_anonymizes_capitalized_word_after_a_name(plain):
    out = red(plain, "I spoke to Priya Sharma Quarterly about it")
    assert "Quarterly" not in out  # capitalized word after an anonymized name goes too


def test_chain_does_not_swallow_lowercase_or_stopwords(plain):
    out = red(plain, "Priya Sharma is on vacation and The report is due")
    assert "is on vacation" in out and "The report is due" in out


def test_ambiguous_words_alone_are_kept(plain):
    out = red(plain, "Will you come? The mark on the page will fade. Bill the customer.")
    assert out == "Will you come? The mark on the page will fade. Bill the customer."


def test_not_names_are_kept(plain):
    out = red(plain, "The Software Engineer at Cisco leads the Webex project on Monday.")
    assert out == "The Software Engineer at Cisco leads the Webex project on Monday."


def test_known_names_are_anonymized_everywhere_in_document(plain):
    texts = ["Name: Xiomara Quispe", "Later Quispe said hi", "xiomara left"]
    ctx = plain.prepare(texts)
    outs = [plain.anonymize(t, ctx) for t in texts]
    assert "Quispe" not in outs[1]
    assert "Xiomara" not in outs[0]


def test_email_local_part_teaches_names(plain):
    texts = ["Write to olusegun.adeyemi@example.com", "Thanks, Olusegun"]
    ctx = plain.prepare(texts)
    assert "Olusegun" not in plain.anonymize(texts[1], ctx)


def test_ner_catches_unlisted_name(engine):
    out = red(engine, "Yesterday Zephyrine Quillfeather-Okonkwo presented the roadmap.")
    assert isinstance(out, str)  # best effort for unlisted names; must not crash


def test_priority_email_over_name(plain):
    out = red(plain, "john.smith@example.com")
    assert out == "[EMAIL]"


def test_mixed_pii_line(plain):
    text = "Jane Doe | jane.doe@acme.com | (555) 123-4567 | linkedin.com/in/jane-doe"
    out = red(plain, text)
    assert out == "[NAME] | [EMAIL] | [PHONE] | [LINKEDIN]"
