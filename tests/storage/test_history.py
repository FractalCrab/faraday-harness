

from faraday_harness.storage.history import EditHistory


def test_edit_history_multi_turn_undo(tmp_path):
    file_a = tmp_path / "a.txt"
    file_b = tmp_path / "b.txt"
    file_a.write_text("orig")

    history = EditHistory()
    # Turn 1: modify a.txt twice (snapshot keeps original)
    history.begin_turn()
    history.record(file_a)
    file_a.write_text("step1")
    history.record(file_a)
    file_a.write_text("step2")

    # Turn 2: create b.txt and edit a.txt again
    history.begin_turn()
    history.record(file_b)
    file_b.write_text("new")
    history.record(file_a)
    file_a.write_text("step3")

    assert history.turn_count == 2
    assert history.undo_last_turn() == sorted([file_a.resolve(), file_b.resolve()])
    assert file_a.read_text() == "step2"
    assert not file_b.exists()

    assert history.undo_last_turn() == [file_a.resolve()]
    assert file_a.read_text() == "orig"
    assert history.undo_last_turn() == []
