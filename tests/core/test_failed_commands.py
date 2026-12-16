"""A model that keeps guessing at failing shell commands is told to stop, then stopped."""

import json

import pytest

from faraday_harness.config import Config
from faraday_harness.core.agent import Agent
from faraday_harness.core.client import Reply
from faraday_harness.interface.plain import PlainUI


class UI(PlainUI):
    def __init__(self, answers=()):
        super().__init__()
        self.asked, self.answers = [], list(answers)

    def approve(self, name, details, allow_always=False):
        self.asked.append(details)
        return (self.answers.pop(0) if self.answers else "yes"), ""


@pytest.fixture
def outputs(tmp_path):
    """Run scripted tool calls in one turn. Returns the tool results and the approvals asked for."""

    def run(*calls, answers=()):
        replies = [
            Reply(tool_calls=[{"id": f"c{i}", "type": "function", "function": {
                "name": name, "arguments": json.dumps(args)}}])
            for i, (name, args) in enumerate(calls)
        ]  # fmt: skip
        replies.append(Reply(text="done"))

        class Client:
            def chat(self, *args, **kwargs):
                return replies.pop(0)

        ui = UI(answers)
        agent = Agent(Config(api_key="k", root=tmp_path), Client(), ui)
        agent.send("go")
        return [m["content"] for m in agent.messages if m["role"] == "tool"], ui.asked

    return run


def sh(command):
    return "run_shell", {"command": command}


def test_different_failing_commands_are_stopped(outputs):
    results, asked = outputs(sh("exit 1"), sh("exit 2"), sh("exit 3"), sh("echo hi"))
    assert "Note" not in results[0]
    assert "Do not guess" in results[1]
    assert "Tell the user" in results[2]
    assert results[3].startswith("Error: run_shell is off")
    assert len(asked) == 3  # the fourth command is never offered or run


def test_success_resets_the_count(outputs):
    results, asked = outputs(sh("exit 1"), sh("exit 1"), sh("true"), sh("exit 1"), sh("echo hi"))
    assert "Note" not in results[3]
    assert "hi" in results[4] and len(asked) == 5


def test_an_edit_resets_the_count_so_tests_can_be_rerun(outputs):
    edit = ("write_file", {"path": "a.py", "content": "x"})
    results, _ = outputs(sh("exit 1"), sh("exit 1"), edit, sh("exit 1"), sh("echo hi"))
    assert "hi" in results[4]


def test_reading_and_declining_do_not_change_the_count(outputs):
    results, _ = outputs(
        sh("exit 1"), ("list_files", {}), sh("exit 1"), sh("echo no"), sh("exit 1"), sh("echo hi"),
        answers=["yes", "yes", "no", "yes"],
    )  # fmt: skip
    assert "declined" in results[3]
    assert results[5].startswith("Error: run_shell is off")
