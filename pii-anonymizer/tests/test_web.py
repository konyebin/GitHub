import io
import json
import zipfile

import pytest

from conftest import FAKE_PII, docx_text, make_docx, make_pdf, make_pptx
from pii_anonymizer.web.app import clean_filename, create_app


@pytest.fixture
def client(engine):
    app = create_app(engine)
    return app.test_client()


def upload(client, job, files):
    data = {"files": [(io.BytesIO(content), name) for name, content in files]}
    return client.post(f"/api/jobs/{job}/files", data=data, content_type="multipart/form-data")


def new_job(client):
    return client.post("/api/jobs").get_json()["job"]


@pytest.fixture
def sample_files(tmp_path):
    make_docx(tmp_path / "resume.docx")
    make_pptx(tmp_path / "deck.pptx")
    make_pdf(tmp_path / "notes.pdf")
    return [(n, (tmp_path / n).read_bytes()) for n in ("resume.docx", "deck.pptx", "notes.pdf")]


def test_index_and_static_served(client):
    assert b"PII Anonymizer" in client.get("/").data
    assert client.get("/static/app.js").status_code == 200
    assert client.get("/static/../app.py").status_code in (403, 404)
    info = client.get("/api/info").get_json()
    assert ".docx" in info["extensions"] and ".ppt" in info["unsupported"]


def test_multi_file_upload_returns_findings_and_downloads(client, sample_files, tmp_path):
    job = new_job(client)
    for name, content in sample_files:  # the UI uploads one file per request
        res = upload(client, job, [(name, content)])
        assert res.status_code == 200
    state = client.get(f"/api/jobs/{job}").get_json()
    assert [f["name"] for f in state["files"]] == ["resume.docx", "deck.pptx", "notes.pdf"]
    for f in state["files"]:
        expected = {"resume.docx": "candidate1.docx", "deck.pptx": "candidate2.pptx", "notes.pdf": "candidate3.docx"}
        assert f["status"] == "anonymized" and f["output_name"] == expected[f["name"]]
        cats = {x["category"] for x in f["findings"]}
        assert "NAME" in cats and "EMAIL" in cats
        row = f["findings"][0]
        assert set(row) == {"category", "original", "location", "placeholder", "detector"}

    # per-file download is the anonymized document
    dl = client.get(f"/api/jobs/{job}/files/0/download")
    assert dl.status_code == 200
    assert "candidate1.docx" in dl.headers["Content-Disposition"]
    z = zipfile.ZipFile(io.BytesIO(dl.data))
    blob = "".join(z.read(n).decode("utf-8", "ignore") for n in z.namelist() if n.endswith(".xml"))
    assert not [s for s in FAKE_PII if s in blob]

    # zip of everything
    zres = client.get(f"/api/jobs/{job}/download.zip")
    names = zipfile.ZipFile(io.BytesIO(zres.data)).namelist()
    assert sorted(names) == ["candidate1.docx", "candidate2.pptx", "candidate3.docx"]

    # no report is ever produced: there is nothing to download that lists the removed values
    for fmt in ("csv", "json"):
        assert client.get(f"/api/jobs/{job}/report.{fmt}").status_code == 404


def test_several_files_in_one_request_and_duplicate_names(client):
    job = new_job(client)
    res = upload(client, job, [("a.txt", b"call (555) 010-9999\n"), ("a.txt", b"call (555) 010-8888\n"), ("A.TXT", b"call (555) 010-7777\n")]).get_json()
    outs = [f["output_name"] for f in res["files"]]
    assert len(set(o.lower() for o in outs)) == 3, outs  # different files that share a name are all kept
    same = upload(client, job, [("a.txt", b"call (555) 010-9999\n")]).get_json()  # the very same file again is not copied
    assert len(same["all"]) == 3


def test_unsupported_and_corrupt_files_do_not_break_batch(client):
    job = new_job(client)
    res = upload(client, job, [("old.ppt", b"x"), ("bad.docx", b"garbage"), ("ok.txt", b"mail xq@example.com\n"), ("pic.png", b"x")]).get_json()
    status = {f["name"]: f["status"] for f in res["files"]}
    assert status == {"old.ppt": "skipped", "bad.docx": "error", "ok.txt": "anonymized", "pic.png": "skipped"}
    assert any("convert" in n for n in res["files"][0]["notes"])
    assert client.get(f"/api/jobs/{job}/files/1/download").status_code == 404  # errors have no output


def test_clean_filename_blocks_paths():
    assert clean_filename("../../etc/passwd") == "passwd"
    assert clean_filename("C:\\Users\\me\\cv.docx") == "cv.docx"
    assert clean_filename("") == "file"
    assert "/" not in clean_filename("a/b\x00c.txt")


def test_path_traversal_filename_stays_in_job(client, tmp_path):
    job = new_job(client)
    res = upload(client, job, [("../../evil.txt", b"mail xq@example.com\n")]).get_json()
    assert res["files"][0]["name"] == "evil.txt" and res["files"][0]["status"] == "anonymized"


def test_host_header_guard_blocks_dns_rebinding(client):
    assert client.get("/api/info", headers={"Host": "evil.example.com"}).status_code == 403
    assert client.get("/api/info", headers={"Host": "localhost:8765"}).status_code == 200
    assert client.get("/api/info", headers={"Host": "127.0.0.1:8765"}).status_code == 200


def test_cross_site_post_is_rejected(client):
    r = client.post("/api/jobs", headers={"Origin": "https://evil.example.com"})
    assert r.status_code == 403
    assert client.post("/api/jobs", headers={"Origin": "http://127.0.0.1:8765"}).status_code == 200


def test_security_headers_and_unknown_job(client):
    r = client.get("/")
    assert "script-src 'self'" in r.headers["Content-Security-Policy"] and r.headers["Cache-Control"] == "no-store"
    assert client.get("/api/jobs/nope").status_code == 404
    assert client.post("/api/jobs/nope/files", data={}).status_code == 404


def test_clear_session_deletes_files(client, sample_files):
    job = new_job(client)
    upload(client, job, [sample_files[0]])
    assert client.delete(f"/api/jobs/{job}").get_json() == {"ok": True}
    assert client.get(f"/api/jobs/{job}").status_code == 404
    assert client.post(f"/api/jobs/{job}/discard").status_code == 200  # idempotent (sendBeacon on tab close)


def test_purge_stale_sessions_removes_only_dead_owners(tmp_path, monkeypatch):
    import os
    import tempfile

    from pii_anonymizer.web import app as webapp

    monkeypatch.setattr(tempfile, "tempdir", str(tmp_path))
    dead = tmp_path / "pii-anonymizer-999999999-abc"
    alive = tmp_path / f"pii-anonymizer-{os.getpid()}-abc"
    legacy = tmp_path / "pii-anonymizer-abcd1234"
    other = tmp_path / "something-else"
    for d in (dead, alive, legacy, other):
        d.mkdir()
    webapp.purge_stale_sessions()
    assert not dead.exists() and not legacy.exists()
    assert alive.exists() and other.exists()


def test_gui_also_saves_copies_to_the_anonymized_files_folder(client, tmp_path):
    job = new_job(client)
    res = upload(client, job, [("note.txt", b"mail xq@example.com\n")]).get_json()
    assert res["files"][0]["output_name"] == "candidate1.docx"
    saved = tmp_path / "anonymized files" / "candidate1.docx"
    assert docx_text(saved) == "mail [EMAIL 1]"
    assert client.get("/api/info").get_json()["saved_dir"] == str(tmp_path / "anonymized files")
    client.delete(f"/api/jobs/{job}")  # clearing the session removes temp files, not the saved copy
    assert saved.exists()


def test_open_folder_and_reveal_use_fixed_server_side_paths(engine, tmp_path):
    calls = []
    client = create_app(engine, opener=lambda folder, reveal=None: calls.append((folder, reveal))).test_client()
    assert client.post("/api/open-folder").get_json()["path"] == str(tmp_path / "anonymized files")
    job = new_job(client)
    upload(client, job, [("note.txt", b"mail xq@example.com\n")])
    assert client.post(f"/api/jobs/{job}/files/0/reveal").status_code == 200
    assert calls == [(tmp_path / "anonymized files", None), (tmp_path / "anonymized files", tmp_path / "anonymized files" / "candidate1.docx")]
    assert client.post(f"/api/jobs/{job}/files/9/reveal").status_code == 404
    assert client.post("/api/open-folder", headers={"Origin": "https://evil.example.com"}).status_code == 403


def test_upload_order_does_not_matter_for_linking(client, tmp_path):
    import openpyxl

    wb = openpyxl.Workbook()
    wb.active.append(["Xiomara Quispe"])
    wb.save(tmp_path / "roster.xlsx")
    sheet = (tmp_path / "roster.xlsx").read_bytes()
    resume = b"Skills: plumbing.\n"

    job = new_job(client)
    first = upload(client, job, [("roster.xlsx", sheet)]).get_json()
    assert first["files"][0]["linked"] is False  # nothing to link to yet
    second = upload(client, job, [("Xiomara Quispe.txt", resume)]).get_json()
    by_name = {f["name"]: f for f in second["all"]}  # the roster was redone now that its resume arrived
    assert by_name["roster.xlsx"]["linked"] and by_name["Xiomara Quispe.txt"]["linked"]
    n = by_name["Xiomara Quispe.txt"]["output_name"].removeprefix("candidate").split(".")[0]
    sheet_row = by_name["roster.xlsx"]["findings"][0]
    assert sheet_row["placeholder"] == f"[CANDIDATE {n}]"
    # a stale unlinked copy of the roster is not left behind in the saved folder
    saved = sorted(p.name for p in (tmp_path / "anonymized files").iterdir())
    assert len(saved) == 2 and f"candidate{n}.docx" in saved
    state = client.get(f"/api/jobs/{job}").get_json()
    assert all("Xiomara" not in json.dumps(f["notes"]) for f in state["files"])


def test_gui_names_workbooks_anonymized_prefix_and_keeps_the_name_across_reruns(client, tmp_path):
    import openpyxl

    wb = openpyxl.Workbook()
    wb.active.append(["Xiomara Quispe", "xq@example.com"])
    wb.save(tmp_path / "scores.xlsx")
    job = new_job(client)
    first = upload(client, job, [("scores.xlsx", (tmp_path / "scores.xlsx").read_bytes())]).get_json()["files"][0]
    assert first["output_name"] == "anonymized_scores.xlsx"
    res = client.post(f"/api/jobs/{job}/rules", json={"rules": [{"phrase": "Nothing Special", "action": "anonymize", "category": "NAME"}], "remember": False})
    assert res.get_json()["files"][0]["output_name"] == "anonymized_scores.xlsx"  # same name after a re-run, no duplicate
    assert sorted(p.name for p in (tmp_path / "anonymized files").iterdir()) == ["anonymized_scores.xlsx"]


def test_save_can_recheck_files_one_at_a_time_for_progress(client):
    job = new_job(client)
    for name in ("a.txt", "b.txt"):
        upload_text_file(client, job, name, "Priya Ramanathan met Xiomara Quispe in Raleigh.\n")
    res = client.post(f"/api/jobs/{job}/rules", json={"rules": [{"phrase": "Priya Ramanathan", "action": "allow", "category": "NAME"}], "rerun": False}).get_json()
    assert res["updated"] == 0 and res["pending_files"] == [0, 1] and res["allowed"] == 1
    # nothing was redone yet: the first file still shows the old state
    before = client.get(f"/api/jobs/{job}").get_json()["files"][0]
    assert "Priya Ramanathan" in [f["original"] for f in before["findings"]]
    after = client.post(f"/api/jobs/{job}/files/0/rerun").get_json()["file"]
    assert "Priya Ramanathan" not in [f["original"] for f in after["findings"]]
    assert client.post(f"/api/jobs/{job}/files/9/rerun").status_code == 404
    assert client.post("/api/jobs/nope/files/0/rerun").status_code == 404


def upload_text_file(client, job, name, text):
    return client.post(f"/api/jobs/{job}/files", data={"files": [(io.BytesIO(text.encode()), name)]}, content_type="multipart/form-data")


def test_page_has_status_column_and_progress_bar(client):
    html = client.get("/").get_data(as_text=True)
    assert 'data-sort="status"' in html and 'id="bar"' in html and "Pending</th>" not in html
    js = client.get("/static/app.js").get_data(as_text=True)
    assert "not saved yet" in js and "/rerun" in js


def test_hidden_elements_really_are_hidden(client):
    # a class with its own display value (the progress bar, buttons) would otherwise ignore the hidden attribute
    assert "[hidden] { display: none !important; }" in client.get("/static/style.css").get_data(as_text=True)


def _sheet_bytes(tmp_path, name, *rows):
    import openpyxl

    wb = openpyxl.Workbook()
    for row in rows:
        wb.active.append(list(row))
    wb.save(tmp_path / name)
    return (tmp_path / name).read_bytes()


def test_uploading_an_updated_workbook_replaces_its_copy_instead_of_adding_one(client, tmp_path):
    import openpyxl

    job = new_job(client)
    v1 = _sheet_bytes(tmp_path, "scores.xlsx", ["Score"], [20])
    v2 = _sheet_bytes(tmp_path, "scores2.xlsx", ["Score"], [20], ["contact xq@example.com"])
    first = upload(client, job, [("scores.xlsx", v1)]).get_json()
    again = upload(client, job, [("scores.xlsx", v1)]).get_json()  # nothing changed: nothing is redone
    assert len(again["all"]) == 1 and again["all"][0]["output_name"] == first["files"][0]["output_name"] == "anonymized_scores.xlsx"
    updated = upload(client, job, [("scores.xlsx", v2)]).get_json()
    assert len(updated["all"]) == 1 and updated["files"][0]["output_name"] == "anonymized_scores.xlsx"
    saved = tmp_path / "anonymized files"
    assert [p.name for p in saved.iterdir()] == ["anonymized_scores.xlsx"]
    values = [c.value for row in openpyxl.load_workbook(saved / "anonymized_scores.xlsx").active.iter_rows() for c in row]
    assert "contact [EMAIL 1]" in values  # the new row is in the refreshed copy


def test_deleting_saved_copies_frees_their_numbers(client, tmp_path):
    job = new_job(client)
    upload(client, job, [("a.txt", b"mail xq@example.com\n")])
    saved = tmp_path / "anonymized files"
    assert [p.name for p in saved.iterdir()] == ["candidate1.docx"]
    (saved / "candidate1.docx").unlink()  # the user cleared the folder in the middle of the session
    upload(client, job, [("b.txt", b"mail yq@example.com\n")])
    assert [p.name for p in saved.iterdir()] == ["candidate1.docx"]  # numbering starts over, no gap or leftover
    upload(client, job, [("c.txt", b"mail zq@example.com\n")])
    assert sorted(p.name for p in saved.iterdir()) == ["candidate1.docx", "candidate2.docx"]  # never overwrites b's copy


def test_numbers_come_from_the_folders_file_names_and_a_rerun_makes_no_extra_copy(client, tmp_path):
    saved = tmp_path / "anonymized files"
    saved.mkdir()
    for n in (1, 3):  # files the tool does not write itself (so it never clears them): only their names matter
        (saved / f"candidate{n}.pdf").write_bytes(b"x")
    job = new_job(client)
    first = upload(client, job, [("a.txt", b"mail xq@example.com\n")]).get_json()["files"][0]
    assert first["output_name"] == "candidate2.docx"  # the gap is filled first
    second = upload(client, job, [("b.txt", b"mail yq@example.com\n")]).get_json()["files"][0]
    assert second["output_name"] == "candidate4.docx"
    client.post(f"/api/jobs/{job}/rules", json={"rules": [{"phrase": "Nothing Special", "action": "anonymize", "category": "NAME"}], "remember": False})
    client.post(f"/api/jobs/{job}/files/0/rerun")
    assert sorted(p.name for p in saved.iterdir()) == ["candidate1.pdf", "candidate2.docx", "candidate3.pdf", "candidate4.docx"]
    (saved / "candidate2.docx").unlink()  # delete one, then redo: its number is simply free again
    again = client.post(f"/api/jobs/{job}/files/0/rerun").get_json()["file"]
    assert again["output_name"] == "candidate2.docx"
    assert len(list(saved.iterdir())) == 4


def test_a_new_session_starts_by_deleting_the_earlier_word_and_excel_files(client, tmp_path):
    saved = tmp_path / "anonymized files"
    saved.mkdir()
    for name in ("candidate1.docx", "candidate2_resume.docx", "anonymized_old.xlsx", "notes.txt"):
        (saved / name).write_bytes(b"old")
    job = new_job(client)
    assert len(list(saved.iterdir())) == 4  # opening a session deletes nothing
    first = upload(client, job, [("a.txt", b"mail xq@example.com\n")]).get_json()["files"][0]
    assert first["output_name"] == "candidate1.docx"
    assert sorted(p.name for p in saved.iterdir()) == ["candidate1.docx", "notes.txt"]
    upload(client, job, [("b.txt", b"mail yq@example.com\n")])  # the same session adds to it, it does not delete again
    assert sorted(p.name for p in saved.iterdir()) == ["candidate1.docx", "candidate2.docx", "notes.txt"]
