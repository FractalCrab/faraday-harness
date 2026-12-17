"""Compatibility checks for the side-by-side build. All network traffic uses the fixture."""

import json
import os
import subprocess
from pathlib import Path

import pytest
from conftest import call, say

from faraday_harness import tools
from faraday_harness.core import context
from faraday_harness.interface.commands import COMMANDS

ROOT = Path(__file__).resolve().parents[1]
RUST = ROOT / "rust" / "src"
binary = os.getenv("FARADAY_TEST_BINARY")
requires_build = pytest.mark.skipif(not binary, reason="Set FARADAY_TEST_BINARY to run Rust")


def test_contracts():
    assert json.loads((RUST / "schemas.json").read_text()) == tools.schemas()
    assert json.loads((RUST / "commands.json").read_text()) == COMMANDS
    assert (RUST / "system.txt").read_text().rstrip() == context.BASE_SYSTEM
    fixture = json.loads((ROOT / "docs" / "rust-port-ui.json").read_text())
    assert fixture["commands"] == COMMANDS
    for plan, key in [(False, "tools"), (True, "plan_tools")]:
        assert fixture[key] == [s["function"]["name"] for s in tools.schemas(read_only=plan)]


@requires_build
def test_cross_resume(groq, monkeypatch):
    monkeypatch.delenv("FARADAY_TEST_BINARY")
    assert groq.run("hello", script=[say("first")]).returncode == 0
    monkeypatch.setenv("FARADAY_TEST_BINARY", binary)
    assert groq.run("-c", "follow", script=[say("second")]).returncode == 0
    monkeypatch.delenv("FARADAY_TEST_BINARY")
    assert groq.run("-c", "more", script=[say("third")]).returncode == 0
    assert [m["content"] for m in groq.sent[1:]] == ["hello", "first", "follow", "second", "more"]
    assert len(list(groq.state.rglob("*.json"))) == 1


@requires_build
def test_policy_and_shell(groq, monkeypatch):
    monkeypatch.setenv("OLLAMA_API_KEY", "must-not-be-inherited")
    write = ("write_file", {"path": "no", "content": "wrong"})
    shell = ("run_shell", {"command": 'echo "[$GROQ_MY_API_KEY$OLLAMA_API_KEY$EXA_API_KEY]"'})
    groq.run("--yes", "--plan", "check", script=[call(write, shell), say("done")])
    assert not (groq.work / "no").exists()
    assert all("disabled in plan" in t for t in groq.outputs)
    failure = ("run_shell", {"command": "exit 1"})
    groq.run("--yes", "try", script=[call(shell, failure, failure, failure, shell), say("done")])
    assert groq.outputs[0] == "exit code 0\n[]\n"
    assert groq.outputs[-1].startswith("Error: run_shell is off")


@requires_build
def test_discovery_and_atomic_edits(groq):
    file = groq.work / "a.py"
    file.write_bytes(b"one\r\ntwo\r\n")
    (groq.work / ".gitignore").write_text("skip.py\n")
    (groq.work / "skip.py").write_text("two")
    outside = groq.work.parent / "outside"
    outside.write_text("two")
    (groq.work / "link.py").symlink_to(outside)
    edits = [{"old_text": "one", "new_text": "1"}, {"old_text": "missing", "new_text": "2"}]
    batch = call(
        ("find_files", {"pattern": "*.py"}),
        ("search_files", {"pattern": "two", "glob": "*.py"}),
        ("multi_edit", {"path": "a.py", "edits": edits}),
        ("write_file", {"path": "link.py", "content": "wrong"}),
    )
    groq.run("--auto-edit", "check", script=[batch, say("done")], stdin="n\n")
    assert groq.outputs[:2] == ["a.py", "a.py:2: two"]
    assert "edit #2 failed" in groq.outputs[2]
    assert "declined" in groq.outputs[3]
    assert file.read_bytes() == b"one\r\ntwo\r\n"
    assert outside.read_text() == "two"


@requires_build
def test_tools_use_local_services(groq, monkeypatch):
    base = f"http://127.0.0.1:{groq.server.server_port}"
    monkeypatch.setenv("WEATHER_FORECAST_URL", base)
    monkeypatch.setenv("SEARXNG_URL", base)
    monkeypatch.setenv("FARADAY_SEARCH_PROVIDER", "searxng")
    data = {"current": {"temperature_2m": 5.0, "weather_code": 0}}
    results = {"results": [{"title": "Test", "url": "https://example.org"}]}
    batch = call(("get_weather", {"location": "50,1"}), ("web_search", {"query": "demo"}))
    groq.run("test", script=[batch, (200, data), (200, results), say("done")])
    weather_output, search_output = groq.outputs
    for name, arg, body, tool in [
        ("weather", "50,1", data, weather_output),
        ("search", "demo", results, search_output),
    ]:
        groq.script.append((200, body))
        exe = Path(binary).resolve().with_name("faraday-" + name)
        result = subprocess.run([exe, arg], check=True, capture_output=True, text=True, timeout=10)
        assert result.stdout == tool + "\n"
    assert "5.0°C" in weather_output
    assert "https://example.org" in search_output


@requires_build
def test_restricted_fetch(groq):
    calls = call(("web_fetch", {"url": "http://127.0.0.1/"}))
    groq.run("--plan", "check", script=[calls, say("done")])
    assert "public address" in groq.outputs[0]


@requires_build
def test_first_edit_survives_interrupted_batch(groq):
    batch = call(
        ("write_file", {"path": "saved", "content": "text"}),
        ("run_shell", {"command": "sleep 20"}),
    )
    import signal
    import time

    groq.script.append(batch)
    env = os.environ | {
        "GROQ_BASE_URL": f"http://127.0.0.1:{groq.server.server_port}",
        "GROQ_MY_API_KEY": "fake-key",
        "XDG_STATE_HOME": str(groq.state),
    }
    with subprocess.Popen(
        [Path(binary).resolve(), "--yes", "try"],
        env=env,
        cwd=groq.work,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
    ) as proc:
        deadline = time.monotonic() + 5
        while not (groq.work / "saved").exists() and time.monotonic() < deadline:
            time.sleep(0.01)
        proc.send_signal(signal.SIGINT)
        _, err = proc.communicate(timeout=5)
    assert "Earlier completed tool steps were kept" in err
    saved = json.loads(next(groq.state.rglob("*.json")).read_text())["messages"]
    assert len(saved[1]["tool_calls"]) == 1
    assert saved[1]["tool_calls"][0]["id"] == saved[2]["tool_call_id"]
    assert "stopped" in saved[3]["content"]


@pytest.mark.parametrize(
    "case",
    json.loads((ROOT / "docs" / "rust-port-ui.json").read_text())["cases"],
    ids=lambda case: case["name"],
)
def test_ui_contract(case, monkeypatch):
    """Replay the static UI protocol used by the Rust terminal adapter."""
    from io import StringIO
    from unittest.mock import Mock

    from rich.console import Console

    from faraday_harness.interface import terminal
    from faraday_harness.interface.plain import PlainUI

    out, err = StringIO(), StringIO()
    monkeypatch.setattr("sys.stdout", out)
    monkeypatch.setattr("sys.stderr", err)
    if case["width"] is None:
        ui = PlainUI()
    else:
        console = Console(
            file=out,
            width=case["width"],
            height=24,
            force_terminal=False,
            color_system=None,
            highlight=False,
        )
        ui = terminal.TerminalUI(None, console)
        for cls in (terminal.Live, terminal.Progress):
            monkeypatch.setattr(cls, "start", Mock())
            monkeypatch.setattr(cls, "stop", Mock())
        monkeypatch.setattr(terminal.termios, "tcflush", Mock())
        session = Mock()
        session.prompt.return_value = case.get("answer")
        monkeypatch.setattr(terminal, "PromptSession", lambda: session)

    for op, *args in case["events"]:
        if op == "approve":
            result = ui.approve(*args[:2], allow_always=args[2])
            assert list(result) == case["decision"]
            assert session.prompt.call_args.args[0][0][1] == case["question"]
        else:
            getattr(ui, op)(*args)
    assert (out.getvalue(), err.getvalue()) == (case["stdout"], case["stderr"])
