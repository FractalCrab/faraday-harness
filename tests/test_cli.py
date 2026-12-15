"""End-to-end tests: the real command against the fake server."""

from conftest import call, say

DONE = say("ok")


def test_streams_answer(groq):
    result = groq.run("hello", script=[say("Hel", "lo")])
    assert (result.returncode, result.stdout) == (0, "Hello\n")
    headers, body = groq.requests[0]
    assert headers["Authorization"] == "Bearer fake-key"
    assert "urllib" not in headers["User-Agent"].lower()
    assert body["stream"] is True


def test_runs_parallel_and_fragmented_tool_calls(groq):
    (groq.work / "a.txt").write_text("hello")
    for split in (False, True):
        groq.run(
            "x",
            script=[call(("read_file", {"path": "a.txt"}), ("list_files", {}), split=split), DONE],
        )
        assert groq.outputs == ["1: hello", "a.txt"]


def test_bad_calls_are_reported_to_the_model(groq):
    groq.run(
        "x",
        script=[
            call(("read_file", "{bad"), ("nope", {}), ("read_file", "[1]"), ("read_file", {})),
            DONE,
        ],
    )
    assert all(o.startswith("Error") for o in groq.outputs)
    arguments = [c["function"]["arguments"] for c in groq.sent[-5]["tool_calls"]]
    assert arguments == ["{}"] * 4


def test_approval(groq):
    write = call(("write_file", {"path": "new.txt", "content": "hi\n"}))
    target = groq.work / "new.txt"
    for answer in ("n\n", ""):
        groq.run("x", script=[write, DONE], stdin=answer)
        assert "declined" in groq.outputs[0] and not target.exists()
    groq.run("x", script=[write, DONE], stdin="call it b.txt\n")
    assert groq.outputs[0].endswith("They said: call it b.txt") and not target.exists()
    result = groq.run("x", script=[write, DONE], stdin="y\n")
    assert "+hi" in result.stdout and target.read_text() == "hi\n"


def test_approval_always_and_auto_edit(groq):
    two_writes = [
        call(("write_file", {"path": "a.txt", "content": "one\n"})),
        call(("write_file", {"path": "b.txt", "content": "two\n"})),
        DONE,
    ]
    # Answering 'a' once approves both edits in the session
    groq.run("x", script=two_writes, stdin="a\n")
    assert (groq.work / "a.txt").read_text() == "one\n"
    assert (groq.work / "b.txt").read_text() == "two\n"

    # --auto-edit approves workspace writes without prompting, but still asks for shell
    groq.run(
        "--auto-edit",
        "x",
        script=[
            call(("write_file", {"path": "c.txt", "content": "three\n"})),
            call(("run_shell", {"command": "echo hi"})),
            DONE,
        ],
        stdin="n\n",
    )
    assert (groq.work / "c.txt").read_text() == "three\n"
    assert "declined" in groq.outputs[-1]


def test_approval_shows_hidden_characters(groq):
    run = call(("run_shell", {"command": "echo bad\r\x1b[2Kecho good"}))
    result = groq.run("x", script=[run, DONE], stdin="n\n")
    assert "echo bad\\x0d\\x1b[2Kecho good" in result.stdout


def test_retries_then_succeeds(groq):
    failures = [
        (200, [{"error": {"message": "mid-stream"}}]),
        (200, []),
        (429, {"error": "slow down"}),
        (400, {"error": {"code": "tool_use_failed"}}),
    ]
    assert groq.run("x", script=[*failures, say("fine")]).stdout == "fine\n"


def test_no_retry_once_text_is_shown(groq):
    cut = (200, [{"choices": [{"delta": {"content": "par"}}]}])
    result = groq.run("x", script=[cut, DONE])
    assert result.returncode == 1 and "cut off" in result.stderr and len(groq.requests) == 1


def test_bad_key_fails_at_once(groq):
    result = groq.run("x", script=[(401, {"error": "bad key"})])
    assert result.returncode == 1 and "401" in result.stderr and len(groq.requests) == 1


def test_missing_key(groq):
    result = groq.run("x", key="")
    assert "is not set" in result.stderr and "Traceback" not in result.stderr


def test_step_limit(groq):
    result = groq.run("--max-steps", "3", "x", script=[call(("list_files", {}))] * 3)
    assert "stopped after 3" in result.stderr


def test_failed_turn_is_dropped_but_completed_steps_preserved(groq):
    # Turn 1 fails immediately -> dropped
    groq.run(script=[(401, {}), say("one"), say("two")], stdin="a\nb\nc\n")
    assert [m["content"] for m in groq.sent[1:]] == ["b", "one", "c"]

    # Turn completes a write_file step, then fails on the next model call -> step kept
    write = call(("write_file", {"path": "kept.txt", "content": "hi"}))
    groq.run(
        "--auto-edit",
        script=[write, (401, {}), say("after")],
        stdin="do edit\nfollow up\n/exit\n",
    )
    assert (groq.work / "kept.txt").read_text() == "hi"
    roles = [m["role"] for m in groq.sent[1:]]
    # The assistant note closes the stopped turn, so "follow up" is answered on its own.
    assert roles == ["user", "assistant", "tool", "assistant", "user"]


def test_commands_and_coding_workflows(groq):
    usage = {"x_groq": {"usage": {"prompt_tokens": 1200, "completion_tokens": 34}}}
    models = (200, {"data": [{"id": "b"}, {"id": "a"}]})
    write = call(("write_file", {"path": "temp.py", "content": "x = 1\n"}))
    result = groq.run(
        "--auto-edit",
        script=[
            say("hi", usage=usage),
            models,
            write,
            say("wrote it"),
            say("summary of chat"),
            say("plan reply"),
            say("again"),
        ],
        stdin=(
            "hello\n"
            "/usage\n"
            "/models\n"
            "/model b\n"
            "/reasoning high\n"
            "make file\n"
            "/undo\n"
            "/compact\n"
            "/plan\n"
            "plan this\n"
            "/plan\n"
            "/clear\n"
            "/oops\n"
            "fresh\n"
            "/exit\n"
        ),
    )
    assert "1,200 tokens in, 34 out" in result.stdout and "a\nb\n" in result.stdout
    assert "Reverted 1 file(s): temp.py" in result.stdout
    assert not (groq.work / "temp.py").exists()
    assert "Compacted" in result.stdout
    assert "Plan mode: ON" in result.stdout
    assert "Unknown command /oops" in result.stderr
    assert groq.requests[-1][1]["model"] == "b"
    assert groq.requests[-1][1]["reasoning_effort"] == "high"
    assert [m["content"] for m in groq.sent[1:]] == ["fresh"]
    # The plan-mode request only exposed read-only tools
    plan_req = groq.requests[-2][1]
    assert {t["function"]["name"] for t in plan_req["tools"]} == {
        "list_files",
        "read_file",
        "find_files",
        "search_files",
        "get_weather",
        "web_fetch",
        "web_search",
    }


def test_continue_and_sessions_command(groq):
    groq.run("first", script=[say("one")])
    groq.run("-c", "second", script=[say("two")])
    assert [m["content"] for m in groq.sent[1:]] == ["first", "one", "second"]
    (saved,) = groq.state.rglob("*.json")
    assert saved.stat().st_mode & 0o777 == 0o600

    # List sessions and load session #1
    res = groq.run(script=[say("three")], stdin="/sessions\n/sessions 1\nthird\n/exit\n")
    assert "1." in res.stdout and "Loaded session" in res.stdout
    assert [m["content"] for m in groq.sent[1:]] == ["first", "one", "second", "two", "third"]

    saved.write_text("damaged")
    assert "no earlier chat" in groq.run("-c", "x", script=[DONE]).stderr


def test_outside_file_needs_approval(groq):
    (groq.work.parent / "far.txt").write_text("far")
    read = call(("read_file", {"path": "../far.txt"}))
    result = groq.run("x", script=[read, DONE], stdin="n\n")
    assert "OUTSIDE" in result.stdout and "declined" in groq.outputs[0]
    groq.run("x", script=[read, DONE], stdin="y\n")
    assert groq.outputs == ["1: far"]
    groq.run("--yes", "x", script=[read, DONE])
    assert groq.outputs == ["1: far"]


def test_system_prompt_names_faraday_and_the_current_model(groq):
    groq.run("-m", "some/model", "who are you?", script=[say("I'm Faraday.")])
    system = groq.sent[0]["content"]
    assert system.startswith("You are Faraday") and "running on some/model" in system


def test_project_in_home_directory_uses_tool_approval(groq, monkeypatch):
    home = groq.work.parent / "home"
    home.mkdir()
    monkeypatch.setenv("HOME", str(home))
    destination = home / "Documents/calculator/src/main.rs"
    write = call(("write_file", {
        "path": "~/Documents/calculator/src/main.rs",
        "content": "fn main() {}",
    }))
    request = "Create a Rust calculator in ~/Documents"
    result = groq.run("--auto-edit", request, script=[write, DONE], stdin="n\n")
    assert "OUTSIDE" in result.stdout and str(destination) in result.stdout
    assert "declined" in groq.outputs[0]
    assert not destination.parent.exists()
    assert "built-in approval prompt" in groq.sent[0]["content"]

    result = groq.run("--auto-edit", request, script=[write, DONE], stdin="y\n")
    assert "OUTSIDE" in result.stdout
    assert destination.read_text() == "fn main() {}"
    assert not (groq.work / "calculator").exists()


def test_model_preference_survives_restart_and_temporary_override(groq):
    groq.run(stdin="/model openai/gpt-oss-20b\n/exit\n")
    for args, expected in [
        ((), "openai/gpt-oss-20b"),
        (("-m", "temporary"), "temporary"),
        (("-c",), "openai/gpt-oss-20b"),
    ]:
        groq.run(*args, "hello", script=[DONE])
        assert groq.requests[-1][1]["model"] == expected
    groq.run(stdin="/model reset\n/exit\n")
    groq.run("hello", script=[DONE])
    assert groq.requests[-1][1]["model"] == "openai/gpt-oss-120b"
