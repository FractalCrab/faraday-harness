import io
import os
import pty
import select
import signal
import time

import pytest
from conftest import call, harness_command, say
from prompt_toolkit.document import Document
from rich.console import Console

from faraday_harness.interface.terminal import InputCompleter, TerminalUI, split_blocks

ANSWER = """Intro:

1. one

   more on one

```python
def f():

    return "<div>"
```

A <b>tag</b> and [bank](http://evil.example)."""


@pytest.mark.parametrize(
    ("text", "finished"),
    [
        ("one\n\n", ""),  # the next line could still be indented
        ("one\n\ntwo", "one\n\n"),
        ("1. one\n\n   more", ""),
        ("```\na\n\nb", ""),
        ("````\n```\n\nb", ""),
        ("```\na\n\nb\n```\n\nend", "```\na\n\nb\n```\n\n"),
    ],
)
def test_split_blocks(text, finished):
    assert split_blocks(text) == (finished, text[len(finished) :])


@pytest.mark.parametrize("size", [1, 7, 1000])
def test_answer_is_the_same_however_it_arrives(size, tmp_path):
    console = Console(file=io.StringIO(), width=60)
    ui = TerminalUI(tmp_path / "history", console)
    for start in range(0, len(ANSWER), size):
        ui.write(ANSWER[start : start + size])
    ui.stop()
    lines = [line.rstrip() for line in console.file.getvalue().splitlines()]
    assert lines == [
        "", "Intro:",
        "", " 1 one", "   more on one",
        "", "def f():", "", '    return "<div>"',
        "", "A <b>tag</b> and bank (http://evil.example).",
    ]  # fmt: skip


def test_input_completer_commands_and_at_files(tmp_path):
    (tmp_path / "src").mkdir()
    (tmp_path / "src" / "main.py").write_text("x = 1")
    (tmp_path / "README.md").write_text("hi")

    completer = InputCompleter(tmp_path)
    completer.refresh({"/plan": "toggle plan", "/clear": "new chat"})

    cmd_results = [c.text for c in completer.get_completions(Document("/pl"), None)]
    assert cmd_results == ["/plan"]

    file_results = [c.text for c in completer.get_completions(Document("check @src/m"), None)]
    assert file_results == ["@src/main.py"]


def test_failed_shell_result_shows_tail(tmp_path):
    console = Console(file=io.StringIO(), width=80)
    ui = TerminalUI(tmp_path / "history", console)
    lines = ["exit code 1", *[f"noise {i}" for i in range(20)], "AssertionError: boom"]
    ui.result("\n".join(lines))
    rendered = console.file.getvalue()
    assert "exit code 1" in rendered
    assert "AssertionError: boom" in rendered
    assert "omitted" in rendered


def test_successful_tools_take_one_line_each(tmp_path):
    console = Console(file=io.StringIO(), width=60)
    ui = TerminalUI(tmp_path / "history", console)
    for summary, output in [
        ("path=", "a\nb"),
        ("path=src", "only"),
        ("command=" + "x" * 99, "exit code 0\nhi\n"),
    ]:
        ui.tool("t", summary)
        ui.result(output)
    ui.tool("read_file", "path=nope")
    ui.result("Error: not found")
    lines = [line.rstrip() for line in console.file.getvalue().splitlines() if line.strip()]
    assert lines[:2] == ["* t   2 lines", "* t src  1 line"]
    assert lines[2].startswith("* t xxx") and lines[2].endswith("…  1 line")
    assert lines[3:] == ["* read_file nope  failed", "    Error: not found"]


class Terminal:
    """Runs the real command in a pseudo-terminal."""

    def __init__(self, groq):
        command = harness_command()
        self.pid, self.fd = pty.fork()
        if self.pid == 0:
            signal.signal(signal.SIGINT, signal.default_int_handler)
            os.chdir(groq.work)
            os.environ.update(
                GROQ_BASE_URL=f"http://127.0.0.1:{groq.server.server_port}",
                GROQ_MY_API_KEY="fake-key",
                XDG_STATE_HOME=str(groq.state),
                TERM="xterm-256color",
            )
            os.execv(command[0], command)

    def wait_for(self, text, seconds=10):
        seen, end = "", time.monotonic() + seconds
        while text not in seen:
            assert time.monotonic() < end, f"never saw {text!r} in {seen!r}"
            if select.select([self.fd], [], [], 0.1)[0]:
                seen += os.read(self.fd, 65536).decode(errors="replace")

    def type(self, text):
        os.write(self.fd, text.encode())


def test_chat_in_a_terminal(groq):
    groq.script[:] = [call(("run_shell", {"command": "sleep 30"})), say("still here")]
    terminal = Terminal(groq)
    terminal.wait_for("›")
    terminal.type("first\r")
    terminal.wait_for("instead: ")
    terminal.type("y\r")
    terminal.wait_for("Running")
    terminal.type("\x03")
    terminal.wait_for("Interrupted")
    terminal.wait_for("›")
    terminal.type("two\x1b\rlines\r")
    terminal.wait_for("still here")
    assert [m["content"] for m in groq.sent[1:]] == ["two\nlines"]
    terminal.wait_for("›")
    os.close(terminal.fd)  # closing the window ends the program
    for _ in range(50):
        if os.waitpid(terminal.pid, os.WNOHANG)[0]:
            return
        time.sleep(0.1)
    os.kill(terminal.pid, signal.SIGKILL)
    pytest.fail("still running after the terminal closed")


def test_fetch_status_visible_on_summary_line(tmp_path):
    console = Console(file=io.StringIO(), width=60)
    ui = TerminalUI(tmp_path / "history", console)
    ui.tool("web_fetch", "2000  url=https://realpython.com/python-lazy-imports/")
    ui.result("Error: ValueError: HTTP 404: Page unavailable. Use web_search.")
    summary = console.file.getvalue().strip().splitlines()[0]
    assert summary.endswith("HTTP 404")
