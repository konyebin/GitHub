import history


def wb(name="a.xlsx", sha="abc123"):
    return {"name": name, "sha1": sha}


def state(decisions=None, hire=0.85, standby=0.7):
    return {"decisions": decisions or {}, "hire_th": hire, "standby_th": standby}


def test_snapshot_records_and_dedupes(tmp_path):
    first = history.write_snapshot(tmp_path, state(), wb(), b"xl", by="ann@cisco.com")
    assert first and first["reason"] == "First saved version" and first["by"] == "ann@cisco.com"
    assert history.write_snapshot(tmp_path, state(), wb(), b"xl", by="ann@cisco.com") is None
    second = history.write_snapshot(tmp_path, state({"Sam": {"status": "Hire"}}), wb(), b"xl", by="bob@cisco.com")
    assert second["reason"] == "Sam: status Hire"
    listed = history.list_snapshots(tmp_path)
    assert [s["by"] for s in listed] == ["bob@cisco.com", "ann@cisco.com"]
    assert history.workbook_for(tmp_path, "abc123") == b"xl"


def test_reasons(tmp_path):
    history.write_snapshot(tmp_path, state({"Sam": {"status": "Hire"}}), wb(), b"x", by="a")
    r = history.write_snapshot(tmp_path, state({"Sam": {"status": "Hire", "emp_no": "E1"}}), wb(), b"x", by="a")
    assert r["reason"] == "Sam: employee # E1"
    r = history.write_snapshot(tmp_path, state({"Sam": {"status": "Hire"}}), wb(), b"x", by="a")
    assert r["reason"] == "Sam: employee # cleared"
    r = history.write_snapshot(tmp_path, state({"Sam": {}, "Al": {"status": "No Hire"}}), wb(), b"x", by="a")
    assert r["reason"] == "2 candidates updated"
    r = history.write_snapshot(tmp_path, state({"Sam": {}, "Al": {"status": "No Hire"}}, hire=0.9), wb(), b"x", by="a")
    assert r["reason"] == "Score bands changed"
    r = history.write_snapshot(tmp_path, state({"Sam": {}, "Al": {"status": "No Hire"}}, hire=0.9), wb("b.xlsx", "def456"), b"y", by="a")
    assert r["reason"] == "Workbook set to b.xlsx"
    assert history.workbook_for(tmp_path, "def456") == b"y"


def test_load_snapshot_rejects_paths(tmp_path):
    history.write_snapshot(tmp_path, state(), wb(), b"x", by="a")
    sid = history.list_snapshots(tmp_path)[0]["id"]
    assert history.load_snapshot(tmp_path, sid)["state"]["hire_th"] == 0.85
    assert history.load_snapshot(tmp_path, "../x") is None
    assert history.workbook_for(tmp_path, "../x") is None


def test_pruning_keeps_newest(tmp_path, monkeypatch):
    monkeypatch.setattr(history, "MAX_SNAPSHOTS", 3)
    for i in range(6):
        history.write_snapshot(tmp_path, state({"n": {"notes": str(i)}}), wb(sha=f"s{i}"), b"x", by="a")
    snaps = history.list_snapshots(tmp_path, limit=None)
    assert len(snaps) == 3
    assert snaps[0]["state"]["decisions"]["n"]["notes"] == "5"
    assert history.workbook_for(tmp_path, "s0") is None and history.workbook_for(tmp_path, "s5") == b"x"


def test_access_log(tmp_path):
    history.log_access(tmp_path, "ann@cisco.com", "10.0.0.1")
    history.log_access(tmp_path, "", "")
    log = history.read_access_log(tmp_path)
    assert [e["user"] for e in log] == ["unknown", "ann@cisco.com"]
