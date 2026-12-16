"""Shell command execution tool with process-group cleanup and API key redaction."""

import os
import signal
import subprocess
from pathlib import Path

from faraday_harness.config import PROVIDERS
from faraday_harness.integrations.search_common import EXA_KEY_VAR
from faraday_harness.tools.registry import tool

SECRETS = {EXA_KEY_VAR, *(p.key_var for p in PROVIDERS.values())}
SHELL_TIMEOUT = 60
MAX_SHELL_TIMEOUT = 600


@tool(
    f"Run a shell command in the working directory (default {SHELL_TIMEOUT}s limit, max {MAX_SHELL_TIMEOUT}s).",
    approval=True,
    category="shell",
    truncate="head_tail",
    command="Command to run",
    timeout="Optional timeout in seconds (1-600; 0 uses default)",
)
def run_shell(root: Path, command: str, timeout: int = 0) -> str:
    limit = min(timeout, MAX_SHELL_TIMEOUT) if timeout > 0 else SHELL_TIMEOUT
    # API keys are withheld so a command cannot print them into the chat.
    env = {k: v for k, v in os.environ.items() if k not in SECRETS}
    process = subprocess.Popen(
        command,
        shell=True,
        cwd=root,
        env=env,
        stdin=subprocess.DEVNULL,
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
        text=True,
        errors="replace",
        start_new_session=True,  # lets us stop the command and everything it started
    )
    try:
        output, _ = process.communicate(timeout=limit)
    except BaseException as e:  # including Ctrl-C
        try:
            os.killpg(process.pid, signal.SIGKILL)
        except ProcessLookupError:
            pass
        output, _ = process.communicate()
        if isinstance(e, subprocess.TimeoutExpired):
            return f"Stopped after {limit}s\n{output}"
        raise
    return f"exit code {process.returncode}\n{output}"
