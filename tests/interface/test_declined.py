"""A tool call the user turned down is shown as declined, not as a failure."""

import io

from rich.console import Console

from faraday_harness.interface.terminal import TerminalUI


def shown(tmp_path, output):
    console = Console(file=io.StringIO(), width=100, force_terminal=False)
    ui = TerminalUI(tmp_path / "history", console)
    ui.current = "run_shell", "open -a Music"
    ui.result(output)
    return console.file.getvalue()


def test_declined_is_one_line_and_not_a_failure(tmp_path):
    text = shown(tmp_path, "The user declined this tool call. They said: use the web")
    assert "run_shell open -a Music  declined" in text
    assert "failed" not in text and "They said" not in text


def test_real_failures_still_show_why(tmp_path):
    text = shown(tmp_path, "exit code 1\nno such app")
    assert "failed" in text and "no such app" in text
