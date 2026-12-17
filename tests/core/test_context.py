import subprocess
from datetime import date

from faraday_harness.core import context


def test_context_instructions_and_git_diff(tmp_path):
    (tmp_path / "AGENTS.md").write_text("Always run pytest.")
    (tmp_path / "app.py").write_text("print('hi')\n")

    prompt = context.build_system_prompt(tmp_path, read_only=True)
    assert "Always run pytest." in prompt
    assert "PLAN MODE (READ-ONLY)" in prompt
    assert "app.py" in prompt
    assert date.today().isoformat() in prompt
    assert context.git_diff(tmp_path) == "Not a git repository."

    # Initialize a git repo and check summary + diff
    subprocess.run(["git", "init", "-q"], cwd=tmp_path, check=True)
    subprocess.run(["git", "config", "user.email", "t@example.com"], cwd=tmp_path, check=True)
    subprocess.run(["git", "config", "user.name", "Test"], cwd=tmp_path, check=True)
    subprocess.run(["git", "add", "app.py"], cwd=tmp_path, check=True)
    subprocess.run(["git", "commit", "-q", "-m", "init"], cwd=tmp_path, check=True)

    (tmp_path / "app.py").write_text("print('bye')\n")
    diff_out = context.git_diff(tmp_path)
    assert "-print('hi')" in diff_out and "+print('bye')" in diff_out
    assert "Git:" in context.workspace_overview(tmp_path)


def test_prompt_says_apps_can_be_opened(tmp_path):
    prompt = context.build_system_prompt(tmp_path)
    assert "open and control apps" in prompt and "run_shell" in prompt
    assert "Never open an app or browser unless the user asked" in prompt
