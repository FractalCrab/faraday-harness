

from faraday_harness.storage import sessions


def test_sessions_list_and_load(tmp_path, monkeypatch):
    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path / "state"))
    root = tmp_path / "proj"
    root.mkdir()
    p1 = sessions.folder() / "20260101-000001-000001.json"
    p2 = sessions.folder() / "20260101-000002-000002.json"
    sessions.save(p1, root, [{"role": "user", "content": "first question"}])
    sessions.save(p2, root, [{"role": "user", "content": "second question"}])

    listed = sessions.list_sessions(root)
    assert [s.preview for s in listed] == ["second question", "first question"]
    assert sessions.load(listed[1].path) == [{"role": "user", "content": "first question"}]
