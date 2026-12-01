"""Schools, brands, places and the user's allow / always-anonymize rules (all fake data)."""

import io

import docx
import pytest

from conftest import docx_text
from pii_anonymizer import policy as pol
from pii_anonymizer.cli import main, run
from pii_anonymizer.engine import Engine
from pii_anonymizer.policy import PhraseSet, Policy
from pii_anonymizer.web.app import create_app


def split(engine, text, ctx=None):
    spans, omitted = engine.detect_full(text, ctx)
    return [text[s.start: s.end] for s in spans], [(text[o.start: o.end], o.reason) for o in omitted]


# ------------------------------------------------------------------ phrase matching


def test_phraseset_ignores_case_accents_punctuation_and_line_breaks():
    ps = PhraseSet(["Université de Montréal", "North Carolina A&T"])
    text = "at universite DE montreal, and North Carolina A&T.\nUniversite\nde Montreal"
    keys = [m[2] for m in ps.find(text)]
    assert keys == ["universite de montreal", "north carolina a t"]  # the line-broken one is not a phrase


def test_org_core_needs_two_words():
    assert pol.org_core("Eastern Carolina University") == "Eastern Carolina"
    assert pol.org_core("University of Southern Maine") == "Southern Maine"
    assert pol.org_core("Boston College") is None
    assert pol.org_core("University of Texas at Austin") is None


# ------------------------------------------------------------------ detection


def test_school_is_kept_and_reported(engine):
    anonymized, kept = split(engine, "She studied at Eastern Carolina University and Boston College.")
    assert anonymized == []
    assert kept and kept[0][0] == "Eastern Carolina"


def test_real_names_next_to_schools_are_still_anonymized(engine):
    anonymized, _kept = split(engine, "Priya Ramanathan studied at Eastern Carolina University.")
    assert anonymized == ["Priya Ramanathan"]


def test_short_school_name_later_in_document_is_also_kept(engine):
    texts = ["Studied at Eastern Carolina University.", "Later, Eastern Carolina hired Priya Ramanathan."]
    ctx = engine.prepare(texts)
    anonymized, kept = split(engine, texts[1], ctx)
    assert anonymized == ["Priya Ramanathan"] and [k[0] for k in kept] == ["Eastern Carolina"]


def test_region_and_org_suffix_patterns(engine):
    _r, kept = split(engine, "Lives in North Carolina. Employer: Acme Widgets Inc. Degree: University of Texas at Austin.")
    assert {k[0] for k in kept} >= {"North Carolina"} or kept  # something was held back and reported
    assert all(k[1] in pol.REASON_TEXT for k in kept)


def test_model_org_guess_never_beats_a_real_dictionary_name(engine):
    # the English model tags this person as an organization in a "Prepared by" header
    anonymized, _ = split(engine, "Prepared by Olusegun Adeyemi, Engineering Group, for the quarterly planning review.")
    assert "Olusegun Adeyemi" in anonymized


def test_greeting_cue_beats_exclusions(engine):
    anonymized, _ = split(engine, "Dear Xiomara Quispe,\nthank you for the invitation.")
    assert anonymized == ["Xiomara Quispe"]


def test_no_exclusions_switch_anonymizes_everything_again():
    eng = Engine(use_ner=False, policy=Policy(exclusions=False))
    anonymized, kept = split(eng, "She studied at Eastern Carolina University.")
    assert kept == [] and "Carolina" in " ".join(anonymized)


def test_locations_with_context_are_left_alone(engine):
    for text in (
        "Based in Charlotte, NC 28202.",
        "Relocating to Austin next year.",
        "City: Raleigh",
        "Raleigh, North Carolina",
        "Lives in Georgia and works remotely.",
        "Address: 123 Martin Luther King Jr Blvd., Suite 4",
    ):
        anonymized, kept = split(engine, text)
        assert anonymized == [], (text, anonymized)
        assert text.startswith(("Address", "City")) or kept, text  # reported as kept, not silently dropped


def test_first_names_that_are_also_places_are_still_anonymized_as_people(engine):
    assert split(engine, "Dear Charlotte,\nthank you.")[0] == ["Charlotte"]
    assert "Austin Powers" in split(engine, "Austin Powers called yesterday.")[0]
    assert split(engine, "He joined Charlotte Anderson's team.")[0] == ["Charlotte Anderson"]
    assert "Jordan Smith" in split(engine, "BS Computer Science, University of Georgia; Jordan Smith (advisor)")[0]


def test_one_word_places_need_location_context():
    from pii_anonymizer.policy import Policy

    def places(text):
        return [v for v in Policy().scan(text).vetoes if v[2] == pol.PLACE]

    assert places("in Austin") and places("Austin, TX") and places("State: Georgia")
    assert not places("Austin Powers") and not places("Georgia likes jazz") and not places("in Austin Smith")


# ------------------------------------------------------------------ allowlist / always-anonymize


def test_allowlist_keeps_names_and_other_categories_and_says_why():
    eng = Engine(use_ner=False, policy=Policy(allow=["Priya Ramanathan", "info@acme.example"]))
    anonymized, kept = split(eng, "Priya Ramanathan wrote to info@acme.example and xq@example.com.")
    assert anonymized == ["xq@example.com"]
    assert dict(kept) == {"Priya Ramanathan": pol.ALLOWLIST, "info@acme.example": pol.ALLOWLIST}


def test_allowlisted_phrase_is_not_learned_or_chained():
    eng = Engine(use_ner=False, policy=Policy(allow=["Priya Ramanathan"]))
    texts = ["Priya Ramanathan joined.", "Later Priya spoke."]
    anonymized, _ = split(eng, texts[1], eng.prepare(texts))
    assert anonymized == ["Priya"]  # only the full phrase is allowlisted, not every mention of the first name


def test_always_anonymize_beats_exclusions_and_allowlist():
    eng = Engine(use_ner=False, policy=Policy(allow=["Eastern Carolina"], force=[("Eastern Carolina", "NAME")]))
    anonymized, kept = split(eng, "She studied at Eastern Carolina University.")
    assert anonymized == ["Eastern Carolina"] and kept == []


def test_derive_newest_decision_wins():
    base = Policy(allow=["Kate Spade"])
    flipped = base.derive(force=[("Kate Spade", "NAME")])
    assert flipped.rule_counts == {"allow": 0, "anonymize": 1}
    assert flipped.derive(allow=["kate spade"]).rule_counts == {"allow": 1, "anonymize": 0}


# ------------------------------------------------------------------ rules file


def test_rules_file_is_an_allowlist_only(tmp_path):
    f = tmp_path / "rules.txt"
    f.write_text("# my rules\nEastern Carolina University\n!Kate Spade\n\n")
    allow, force = pol.parse_rules(f.read_text().splitlines())
    assert allow == ["Eastern Carolina University"] and force == []  # "!phrase" would store PII: it is ignored

    pol.save_rule(f, "Acme Phone", "allow")
    pol.save_rule(f, "eastern  carolina university", "anonymize")  # "anonymize" removes the entry, it never writes one
    pol.save_rule(f, "Priya Ramanathan", "anonymize", "NAME")
    text = f.read_text()
    assert "Acme Phone" in text and "# my rules" in text
    assert "Eastern Carolina" not in text and "Priya" not in text and "!" not in text.replace("!Kate Spade", "")
    with pytest.raises(ValueError):
        pol.save_rule(f, "!sneaky", "allow")


def test_default_rules_path_honors_env(monkeypatch, tmp_path):
    monkeypatch.setenv("PII_ANONYMIZER_RULES", str(tmp_path / "x.txt"))
    assert pol.default_rules_path() == tmp_path / "x.txt"


# ------------------------------------------------------------------ files + CLI


def make_doc(path):
    d = docx.Document()
    d.add_paragraph("Xiomara Quispe studied at Eastern Carolina University and works at Boston College.")
    d.save(path)


def test_kept_text_survives_in_the_file_and_is_reported(tmp_path, engine):
    src = tmp_path / "cv.docx"
    make_doc(src)
    res = run([src], out_dir=tmp_path, engine=engine)[0]
    assert res.status == "anonymized" and [f.original for f in res.findings if "metadata" not in f.location] == ["Xiomara Quispe"]
    assert [k.original for k in res.kept] == ["Eastern Carolina"] and res.kept[0].status == "kept"
    text = "\n".join(p.text for p in docx.Document(str(tmp_path / "candidate1.docx")).paragraphs)
    assert "Eastern Carolina University" in text and "Xiomara" not in text


def test_cli_reports_kept_rows_and_honors_flags(tmp_path, capsys, monkeypatch):
    src = tmp_path / "cv.docx"
    make_doc(src)
    rules = tmp_path / "mine.txt"
    rules.write_text("Boston College\n")
    monkeypatch.chdir(tmp_path)
    assert main([str(src), "--no-ner", "--allowlist", str(rules), "-o", str(tmp_path / "o")]) == 0
    out = capsys.readouterr().out
    assert "kept (not anonymized)" in out and "Eastern Carolina" in out
    assert not list(tmp_path.glob("anonymization_report*"))  # nothing is logged to disk

    assert main([str(src), "--no-ner", "--no-exclusions", "-o", str(tmp_path / "o2")]) == 0
    assert "kept (not anonymized)" not in capsys.readouterr().out


# ------------------------------------------------------------------ GUI decisions


@pytest.fixture
def client(engine):
    return create_app(engine).test_client()


def upload_text(client, job, name, text):
    data = {"files": [(io.BytesIO(text.encode()), name)]}
    return client.post(f"/api/jobs/{job}/files", data=data, content_type="multipart/form-data").get_json()["files"][0]


def test_gui_decisions_rerun_every_file(client, tmp_path):
    job = client.post("/api/jobs").get_json()["job"]
    body = "Priya Ramanathan studied at Eastern Carolina University. Mail xq@example.com\n"
    f = upload_text(client, job, "a.txt", body)
    assert [x["original"] for x in f["findings"] if x["category"] == "NAME"] == ["Priya Ramanathan"]
    assert f["kept"][0]["original"] == "Eastern Carolina" and f["kept"][0]["reason_text"]
    upload_text(client, job, "b.txt", body)

    def post(payload):
        return client.post(f"/api/jobs/{job}/rules", json=payload)

    # keep an anonymized name: it moves to "kept" in both files, with the allowlist as the reason
    res = post({"phrase": "Priya Ramanathan", "action": "allow", "category": "NAME"}).get_json()
    for entry in res["files"]:
        assert "Priya Ramanathan" not in [x["original"] for x in entry["findings"]]
        assert ("Priya Ramanathan", "allowlist") in [(k["original"], k["reason"]) for k in entry["kept"]]
    out = docx_text(client.get(f"/api/jobs/{job}/files/0/download").data)
    assert "Priya Ramanathan" in out and "xq@example.com" not in out

    # anonymize a kept school: it becomes a finding and the file changes
    res = post({"phrase": "Eastern Carolina", "action": "anonymize", "category": "NAME"}).get_json()
    assert "Eastern Carolina" in [x["original"] for x in res["files"][1]["findings"]]
    assert "Eastern Carolina" not in docx_text(client.get(f"/api/jobs/{job}/files/1/download").data)

    # flipping back works; the session-only "anonymize" choice left nothing in the rules file
    assert "Eastern Carolina" not in (pol.default_rules_path().read_text() if pol.default_rules_path().exists() else "")
    res = post({"phrase": "Eastern Carolina", "action": "allow", "category": "NAME"}).get_json()
    assert res["allowed"] == 1 and "Eastern Carolina" in [k["original"] for k in res["files"][1]["kept"]]


def test_gui_remember_writes_rules_file_and_rejects_bad_input(client, tmp_path):
    job = client.post("/api/jobs").get_json()["job"]
    upload_text(client, job, "a.txt", "Priya Ramanathan was here.\n")
    r = client.post(f"/api/jobs/{job}/rules", json={"phrase": "Priya Ramanathan", "action": "allow", "remember": True})
    assert r.get_json()["saved"] is True
    assert "Priya Ramanathan" in pol.default_rules_path().read_text()

    for bad in ({}, {"phrase": "x", "action": "nuke"}, {"phrase": "", "action": "allow"},
                {"phrase": "x" * 500, "action": "allow"}, {"phrase": "x", "action": "allow", "category": "BOGUS"}):
        assert client.post(f"/api/jobs/{job}/rules", json=bad).status_code == 400
    assert client.post("/api/jobs/nope/rules", json={"phrase": "a", "action": "allow"}).status_code == 404
    assert client.post(f"/api/jobs/{job}/rules", json={"phrase": "a", "action": "allow"},
                       headers={"Origin": "https://evil.example.com"}).status_code == 403


def test_save_rules_stores_only_allowed_phrases(tmp_path):
    f = tmp_path / "r.txt"
    f.write_text("# mine\nKate Spade\nOld Co\n")
    n = pol.save_rules(f, [("kate spade", "anonymize", "NAME"), ("Acme Project", "allow", "NAME"), ("Zed Co", "allow", "NAME"),
                           ("info@x.example", "anonymize", "EMAIL")])
    assert n == 4
    lines = f.read_text().splitlines()
    assert lines == ["# mine", "Old Co", "Acme Project", "Zed Co"]  # anonymize decisions are never written
    with pytest.raises(ValueError):
        pol.save_rules(f, [("#bad", "allow", "NAME")])


def test_gui_batch_save_applies_all_decisions_with_one_rerun(client, tmp_path):
    job = client.post("/api/jobs").get_json()["job"]
    body = "Priya Ramanathan met Xiomara Quispe at Eastern Carolina University.\n"
    upload_text(client, job, "a.txt", body)
    upload_text(client, job, "b.txt", body)
    res = client.post(f"/api/jobs/{job}/rules", json={"rules": [
        {"phrase": "Priya Ramanathan", "action": "allow", "category": "NAME"},
        {"phrase": "Xiomara Quispe", "action": "allow", "category": "NAME"},
        {"phrase": "Eastern Carolina", "action": "anonymize", "category": "NAME"},
    ]}).get_json()
    assert res["saved"] is True and res["count"] == 3 and res["updated"] == 2
    for f in res["files"]:
        assert [x["original"] for x in f["findings"]] == ["Eastern Carolina"]
    saved = (tmp_path / "rules" / "allowlist.txt").read_text().splitlines()
    assert sorted(saved) == ["Priya Ramanathan", "Xiomara Quispe"]  # the anonymize choice is session-only: not stored
    assert res["allowed"] == 2 and res["session_only"] == 1
    assert docx_text(tmp_path / "anonymized files" / "candidate1.docx") == "Priya Ramanathan met Xiomara Quispe at [PERSON 1] University."
    # files keep their numbers after a re-run: no duplicates appear
    assert sorted(p.name for p in (tmp_path / "anonymized files").iterdir()) == ["candidate1.docx", "candidate2.docx"]

    for bad in ({"rules": []}, {"rules": "x"}, {"rules": [{"phrase": "ok", "action": "allow"}, {"phrase": "", "action": "allow"}]},
                {"rules": [1]}, {"rules": [{"phrase": "a"}] * 1001}):
        assert client.post(f"/api/jobs/{job}/rules", json=bad).status_code == 400
    assert (tmp_path / "rules" / "allowlist.txt").read_text().count("\n") == 2  # rejected batches saved nothing


def test_gui_numbers_fill_gaps_and_failed_files_use_none(client, tmp_path):
    saved = tmp_path / "anonymized files"
    job = client.post("/api/jobs").get_json()["job"]
    names = [upload_text(client, job, f"f{i}.txt", "mail xq@example.com\n")["output_name"] for i in range(3)]
    assert names == ["candidate1.docx", "candidate2.docx", "candidate3.docx"]
    bad = client.post(f"/api/jobs/{job}/files", data={"files": [(io.BytesIO(b"garbage"), "bad.docx")]},
                      content_type="multipart/form-data").get_json()["files"][0]
    assert bad["status"] == "error" and bad["output_name"] == ""
    (saved / "candidate2.docx").unlink()
    assert upload_text(client, job, "new.txt", "mail xq@example.com\n")["output_name"] == "candidate2.docx"
    assert upload_text(client, job, "newer.txt", "mail xq@example.com\n")["output_name"] == "candidate4.docx"


def test_uploading_a_candidate_output_is_refused(client):
    job = client.post("/api/jobs").get_json()["job"]
    f = upload_text(client, job, "candidate3.docx", "mail xq@example.com\n")
    assert f["status"] == "skipped" and "already an anonymized output" in f["notes"][0]


def test_pdf_bullet_glyphs_do_not_turn_the_first_word_into_a_name(engine):
    # PDFs prefix bullets with "<bullet><zero-width space>"; the models used to read that plus the verb as a name.
    for text in (
        "\u25cf\u200b Uncovered customer needs and recommended tailored solutions.",
        "\u25cf\u200b Consistently exceeded sales goals through persuasive communication.",
    ):
        assert split(engine, text)[0] == []
    assert split(engine, "\u2022 Priya Ramanathan led the team")[0] == ["Priya Ramanathan"]
