import json
import time

import pytest

from faraday_harness import tools
from faraday_harness.config import Config
from faraday_harness.core.approvals import ApprovalPolicy
from faraday_harness.storage.history import EditHistory
from faraday_harness.tools import search as search_mod
from faraday_harness.tools import shell as shell_mod


@pytest.fixture
def root(tmp_path):
    root = (tmp_path / "root").resolve()
    root.mkdir()
    return root


def run(
    root,
    name,
    answer=None,
    max_output=8000,
    *,
    read_only=False,
    policy=None,
    history=None,
    **args,
):
    """Run a tool. Returns its result and the approval prompts; fails on unexpected ones."""
    prompts = []

    def approve(name, details, *, allow_always=False):
        assert answer is not None, f"unexpected prompt: {details}"
        prompts.append((details, allow_always))
        return answer, ""

    config = Config(api_key="k", root=root, max_output=max_output, read_only=read_only)
    result = tools.run(
        config,
        name,
        json.dumps(args),
        approve,
        started=lambda name, summary: None,
        policy=policy,
        history=history,
    )
    return result, [p[0] for p in prompts]


@pytest.fixture
def secret(root):
    secret = root.parent / "secret"
    secret.write_text("s3cret")
    (root / "link").symlink_to(secret)
    return secret


@pytest.mark.parametrize("path", ["../secret", "link", "{secret}", "~/secret"])
def test_outside_needs_approval(root, secret, path, monkeypatch):
    monkeypatch.setenv("HOME", str(root.parent))
    path = path.format(secret=secret)
    result, (prompt,) = run(root, "read_file", answer=False, path=path)
    assert "declined" in result and f"OUTSIDE {root}: {secret}" in prompt
    assert run(root, "read_file", answer=True, path=path)[0] == "1: s3cret"


def test_outside_write_asks_once_and_shows_diff(root, secret):
    edit = {"path": "../secret", "old_text": "s3", "new_text": "S3"}
    _, (prompt,) = run(root, "edit_file", answer=False, **edit)
    assert "OUTSIDE" in prompt and "+S3cret" in prompt and secret.read_text() == "s3cret"
    assert run(root, "edit_file", answer=True, **edit)[0] == f"Edited {secret}"
    assert secret.read_text() == "S3cret"


def test_outside_contents_do_not_leak_before_approval(root, secret):
    wrong = {"path": "../secret", "old_text": "guess", "new_text": "x"}
    result, prompts = run(root, "edit_file", answer=False, **wrong)
    assert result == "The user declined this tool call." and len(prompts) == 1


def test_search_outside(root, secret):
    (root.parent / "far").write_text("s3cret")
    (root / "deep").mkdir()
    (root / "deep" / "link").symlink_to(root.parent / "far")
    assert run(root, "search_files", pattern="s3cret")[0] == "No matches"  # links are skipped
    result, (prompt,) = run(root, "search_files", answer=True, pattern="s3cret", path="..")
    assert "and everything in it" in prompt and f"{secret}:1: s3cret" in result


def test_inside_does_not_ask(root):
    (root / "a").write_text("hi")
    assert run(root, "read_file", path="a")[0] == "1: hi"
    assert run(root, "read_file", path=str(root / "a"))[0] == "1: hi"
    assert run(root, "list_files")[0] == "a"


def test_read_line_ranges_and_truncation(root):
    (root / "a").write_text("one\ntwo\nthree\nfour\n")
    assert run(root, "read_file", path="a", start_line=2, end_line=3)[0] == "2: two\n3: three"
    # Tolerates stringified integers from models
    assert run(root, "read_file", path="a", start_line="2")[0] == "2: two\n3: three\n4: four"
    assert "past end" in run(root, "read_file", path="a", start_line=99)[0]

    (root / "empty").write_text("")
    assert run(root, "read_file", path="empty")[0] == "(empty file)"

    (root / "big").write_text("\n".join(f"line {i}" for i in range(1, 50)))
    cut = run(root, "read_file", path="big", max_output=60)[0]
    assert "pass start_line=" in cut


def test_find_files_respects_gitignore_and_symlinks(root, secret):
    (root / ".gitignore").write_text("ignored.py\ngen/\n")
    (root / "src").mkdir()
    (root / "gen").mkdir()
    (root / "src" / "app.py").write_text("x = 1")
    (root / "src" / "notes.md").write_text("hi")
    (root / "ignored.py").write_text("x = 2")
    (root / "gen" / "out.py").write_text("x = 3")
    assert run(root, "find_files", pattern="*.py")[0] == "src/app.py"
    assert run(root, "find_files", pattern="**/*.py")[0] == "src/app.py"
    assert run(root, "find_files", pattern="*.md")[0] == "src/notes.md"
    assert "link" not in run(root, "find_files")[0]


def test_edit_and_diagnostics(root):
    file = root / "a.py"
    file.write_bytes(b"one\r\ntwo\r\ntwo\r\n    indented()\r\n")
    tools.edit_file(root, file, "one", "1")
    assert file.read_bytes() == b"1\r\ntwo\r\ntwo\r\n    indented()\r\n"

    # Multiple matches include line numbers
    with pytest.raises(ValueError, match="lines 2, 3"):
        tools.edit_file(root, file, "two", "2")

    # Near-match hint on indentation mismatch
    with pytest.raises(ValueError, match="near line 4"):
        tools.edit_file(root, file, "      indented()", "fixed()")

    # replace_all replaces all matches
    result = tools.edit_file(root, file, "two", "2", replace_all=True)
    assert "2 replacements" in result
    assert file.read_bytes() == b"1\r\n2\r\n2\r\n    indented()\r\n"


def test_multi_edit_atomic(root):
    file = root / "m.py"
    file.write_text("a = 1\nb = 2\nc = 3\n")
    edits = [{"old_text": "a = 1", "new_text": "a = 10"}, {"old_text": "c = 3", "new_text": "c = 30"}]
    result, (prompt,) = run(root, "multi_edit", answer=True, path="m.py", edits=edits)
    assert "Applied 2 edits" in result
    assert "+a = 10" in prompt and "+c = 30" in prompt
    assert file.read_text() == "a = 10\nb = 2\nc = 30\n"

    # Failing second edit leaves file untouched
    bad = [{"old_text": "a = 10", "new_text": "a = 99"}, {"old_text": "missing", "new_text": "x"}]
    err, _ = run(root, "multi_edit", answer=True, path="m.py", edits=bad)
    assert "edit #2 failed" in err
    assert file.read_text() == "a = 10\nb = 2\nc = 30\n"


def test_search_features_and_python_fallback(root, monkeypatch):
    (root / ".gitignore").write_text("skip.py\n")
    (root / "src").mkdir()
    (root / ".git").mkdir()
    (root / "src" / "a.py").write_text("x = 1\ndef Main():\n    return x\n")
    (root / "src" / "b.txt").write_text("def Main():\n")
    (root / "skip.py").write_text("def Main():\n")
    (root / ".git" / "b").write_text("def Main")
    (root / "binary").write_bytes(b"\xff\x00def Main")

    # Test default backend (rg if present, else Python)
    assert run(root, "search_files", pattern=r"def \w+", glob="*.py")[0] == "src/a.py:2: def Main():"
    assert (
        run(root, "search_files", pattern="main", glob="*.py", ignore_case=True)[0]
        == "src/a.py:2: def Main():"
    )
    ctx = run(root, "search_files", pattern="Main", glob="*.py", context_lines=1)[0]
    assert "src/a.py:1- x = 1" in ctx and "src/a.py:3- return x" in ctx

    # Force pure-Python fallback to ensure parity
    monkeypatch.setattr(search_mod.shutil, "which", lambda _name: None)
    assert run(root, "search_files", pattern=r"def \w+", glob="*.py")[0] == "src/a.py:2: def Main():"
    ctx_py = run(root, "search_files", pattern="Main", glob="*.py", context_lines=1)[0]
    assert "src/a.py:1- x = 1" in ctx_py and "src/a.py:3- return x" in ctx_py


def test_shell_hides_key_and_head_tail_truncation(root, monkeypatch):
    monkeypatch.setenv("GROQ_MY_API_KEY", "secret")
    monkeypatch.setenv("EXA_API_KEY", "secret")
    monkeypatch.setenv("OLLAMA_API_KEY", "secret")
    result = tools.run_shell(root, "echo [$GROQ_MY_API_KEY$EXA_API_KEY$OLLAMA_API_KEY]; echo err >&2; false")
    assert result == "exit code 1\n[]\nerr\n"

    # Head + tail truncation preserves failure summary at the end
    cmd = "python3 -c \"print('HEADER'); print('x' * 500); print('FINAL_ERROR')\""
    truncated, _ = run(root, "run_shell", answer=True, max_output=120, command=cmd)
    assert "HEADER" in truncated and "FINAL_ERROR" in truncated and "omitted" in truncated


def test_shell_timeout_stops_children(root, monkeypatch):
    monkeypatch.setattr(shell_mod, "SHELL_TIMEOUT", 0.5)
    started = time.monotonic()
    assert "Stopped after" in tools.run_shell(root, "echo hi; sleep 20 | cat")
    assert time.monotonic() - started < 5


def test_read_only_mode_blocks_writes_and_shell(root):
    (root / "a.txt").write_text("ok")
    assert run(root, "read_file", read_only=True, path="a.txt")[0] == "1: ok"
    assert "plan (read-only)" in run(root, "write_file", read_only=True, path="b.txt", content="x")[0]
    assert "plan (read-only)" in run(root, "run_shell", read_only=True, command="echo hi")[0]
    read_only_names = {s["function"]["name"] for s in tools.schemas(read_only=True)}
    assert read_only_names == {
        "list_files",
        "read_file",
        "find_files",
        "search_files",
        "get_weather",
        "web_fetch",
        "web_search",
    }


def test_always_approval_and_edit_history(root):
    policy = ApprovalPolicy()
    history = EditHistory()
    history.begin_turn()

    res1, prompts1 = run(
        root, "write_file", answer="always", policy=policy, history=history, path="a.txt", content="v1"
    )
    assert "Wrote" in res1 and len(prompts1) == 1

    # Second edit inside root is auto-approved because of session 'always'
    res2, prompts2 = run(
        root,
        "edit_file",
        answer=None,
        policy=policy,
        history=history,
        path="a.txt",
        old_text="v1",
        new_text="v2",
    )
    assert "Edited" in res2 and prompts2 == []
    assert (root / "a.txt").read_text() == "v2"

    # Undo removes newly created file
    assert history.undo_last_turn() == [root / "a.txt"]
    assert not (root / "a.txt").exists()


def test_typed_tool_schemas():
    by_name = {s["function"]["name"]: s["function"]["parameters"] for s in tools.schemas()}
    assert by_name["read_file"]["properties"]["start_line"]["type"] == "integer"
    assert by_name["search_files"]["properties"]["ignore_case"]["type"] == "boolean"
    assert by_name["multi_edit"]["properties"]["edits"]["type"] == "array"


def test_invalid_arguments_report_expected_parameters(root):
    err, _ = run(root, "search_files", regex="London")
    assert "Expected parameters: pattern (required)" in err
    assert "glob" in err
    assert tools.brief('{"location": "London", "days": 1}') == "location=London  days=1"
