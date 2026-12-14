"""Approval policy and session-scoped permission grants."""

import re
import shlex
from dataclasses import dataclass, field

# Shell metacharacters that can chain or redirect arbitrary commands.
_SHELL_META = re.compile(r"[;&|`$><\n\r]")


def parse_decision(answer: str) -> tuple[str, str]:
    """Turn a reply to an approval prompt into (decision, message).

    decision is one of: "yes", "always", or "no".
    """
    cleaned = answer.strip()
    lower = cleaned.lower()
    if lower in ("y", "yes"):
        return "yes", ""
    if lower in ("a", "always"):
        return "always", ""
    if lower in ("", "n", "no"):
        return "no", ""
    return "no", cleaned


def _simple_command_head(command: str) -> str | None:
    """Return the executable name if the command has no shell chaining/redirection."""
    if not command or _SHELL_META.search(command):
        return None
    try:
        tokens = shlex.split(command)
    except ValueError:
        return None
    return tokens[0] if tokens else None


@dataclass
class ApprovalPolicy:
    """Decides which tool calls require confirmation and remembers session grants."""

    auto_approve: bool = False
    auto_edit: bool = False
    allow_edits_in_root: bool = False
    allowed_shell_prefixes: set[str] = field(default_factory=set)
    allowed_shell_exact: set[str] = field(default_factory=set)

    @classmethod
    def from_config(cls, config) -> "ApprovalPolicy":
        return cls(auto_approve=config.auto_approve, auto_edit=config.auto_edit)

    def needs_approval(self, tool_approval: bool, category: str, args: dict, outside: bool) -> bool:
        if self.auto_approve:
            return False
        if outside:
            return True
        if not tool_approval:
            return False
        if category == "edit" and (self.auto_edit or self.allow_edits_in_root):
            return False
        if category == "shell":
            command = str(args.get("command", "")).strip()
            if command in self.allowed_shell_exact:
                return False
            head = _simple_command_head(command)
            if head and head in self.allowed_shell_prefixes:
                return False
        return True

    def can_remember(self, category: str, outside: bool) -> bool:
        """Whether 'always' makes sense for this call (never for paths outside root)."""
        return not outside and category in ("edit", "shell")

    def remember(self, category: str, args: dict, outside: bool) -> None:
        if outside:
            return
        if category == "edit":
            self.allow_edits_in_root = True
        elif category == "shell":
            command = str(args.get("command", "")).strip()
            head = _simple_command_head(command)
            if head:
                self.allowed_shell_prefixes.add(head)
            elif command:
                self.allowed_shell_exact.add(command)
