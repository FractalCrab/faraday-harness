"""Saved chats, so a conversation can be picked up later."""

import json
import os
import time
from dataclasses import dataclass
from pathlib import Path


@dataclass
class SessionSummary:
    path: Path
    name: str
    message_count: int
    preview: str


def folder() -> Path:
    base = os.environ.get("XDG_STATE_HOME") or Path.home() / ".local" / "state"
    return Path(base) / "faraday-harness" / "sessions"


def new_path() -> Path:
    return folder() / f"{time.strftime('%Y%m%d-%H%M%S')}-{time.time_ns() % 10**6:06}.json"


def save(path: Path, root: Path, messages: list) -> None:
    """Write the chat to disk, readable only by this user: it can contain file contents."""
    path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    temporary = path.with_suffix(".tmp")
    descriptor = os.open(temporary, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(descriptor, "w", encoding="utf-8") as f:
        json.dump({"root": str(root), "messages": messages}, f)
    temporary.replace(path)


def load(path: Path) -> list:
    """Load saved messages from a session file."""
    data = json.loads(path.read_text(encoding="utf-8"))
    messages = data["messages"]
    if not isinstance(messages, list):
        raise TypeError("messages must be a list")
    return messages


def list_sessions(root: Path, limit: int = 10) -> list[SessionSummary]:
    """Return recent saved chats for this folder, newest first."""
    sessions_dir = folder()
    if not sessions_dir.exists():
        return []
    found: list[SessionSummary] = []
    for path in sorted(sessions_dir.glob("*.json"), reverse=True):
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
            if data["root"] != str(root):
                continue
            messages = data["messages"]
            if not isinstance(messages, list):
                continue
        except (OSError, ValueError, KeyError, TypeError):
            continue  # damaged file
        first_user = next(
            (m.get("content", "") for m in messages if isinstance(m, dict) and m.get("role") == "user"),
            "",
        )
        preview = " ".join(str(first_user).split())[:60] or "(empty)"
        found.append(SessionSummary(path, path.stem, len(messages), preview))
        if len(found) >= limit:
            break
    return found


def latest(root: Path):
    """Return (path, messages) for the newest chat in this folder, or None."""
    for summary in list_sessions(root, limit=1):
        try:
            return summary.path, load(summary.path)
        except (OSError, ValueError, KeyError, TypeError):
            continue
    return None
