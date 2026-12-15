"""Plain output, for pipes and scripts. terminal.py has the version for terminals."""

import os
import sys

from faraday_harness.interface.common import parse_answer, printable


def make_ui(history, root=None):
    """Pick the interface that suits where input and output are connected."""
    if sys.stdin.isatty() and sys.stdout.isatty() and os.environ.get("TERM") != "dumb":
        from faraday_harness.interface.terminal import TerminalUI

        return TerminalUI(history, root=root)
    return PlainUI()


class PlainUI:
    def __init__(self):
        self.replying = False

    # Used by the agent

    def busy(self, label):
        """Show that something is in progress, until stop or the next output."""

    def reasoning(self, text):
        """Receive streamed reasoning tokens (ignored in plain output)."""

    def write(self, text):
        """Show a piece of the model's answer as it arrives."""
        self.replying = True
        print(printable(text), end="", flush=True)

    def stop(self):
        """Finish whatever is on screen: the answer, or the progress display."""
        if self.replying:
            print(flush=True)
        self.replying = False

    def tool(self, name, summary):
        self.note(f"{name} {summary[:120]}")

    def result(self, output):
        """Show what a tool returned."""

    def approve(self, name, details, *, allow_always=False):
        print(f"\n{printable(name)} wants to run:")
        for line in printable(details).splitlines():
            print(f"  {line}")
        prompt = "Allow? [y/a/N] " if allow_always else "Allow? [y/N] "
        try:
            return parse_answer(input(prompt))
        except EOFError:
            print()
            return "no", ""

    # Used by the command line

    def welcome(self, model, root, loop=False):
        print(f"{model} in {root}\n/help lists commands")

    def replay(self, question, answer):
        """Remind the user where a continued chat left off."""

    def read(self, status, words):
        """Read a message. Raises EOFError when the user is finished."""
        return input("\n> ")

    def info(self, text):
        print(printable(text))

    def note(self, text):
        print(f"[{printable(text)}]", file=sys.stderr)

    def error(self, text):
        print(printable(text), file=sys.stderr)
