"""Per-turn file snapshots, enabling /undo of the agent's last edits."""

from pathlib import Path


class EditHistory:
    """Records original file bytes before modifications, grouped by user turn."""

    def __init__(self):
        self._turns: list[dict[Path, bytes | None]] = []
        self._current: dict[Path, bytes | None] | None = None

    def begin_turn(self) -> None:
        """Start tracking a new user turn."""
        self._current = None

    def record(self, path: Path) -> None:
        """Snapshot a file before its first modification in the current turn."""
        resolved = path.resolve()
        if self._current is None:
            self._current = {}
            self._turns.append(self._current)
        if resolved in self._current:
            return
        self._current[resolved] = resolved.read_bytes() if resolved.exists() else None

    @property
    def can_undo(self) -> bool:
        return bool(self._turns)

    @property
    def turn_count(self) -> int:
        return len(self._turns)

    def touched_files(self) -> list[Path]:
        """Return unique files modified across the session, in order of first edit."""
        seen: dict[Path, None] = {}
        for turn in self._turns:
            for path in turn:
                seen[path] = None
        return list(seen)

    def undo_last_turn(self) -> list[Path]:
        """Revert all file edits from the most recent turn that changed files."""
        if not self._turns:
            return []
        snapshot = self._turns.pop()
        if snapshot is self._current:
            self._current = None
        reverted: list[Path] = []
        for path, original in snapshot.items():
            if original is None:
                if path.exists():
                    path.unlink()
            else:
                path.parent.mkdir(parents=True, exist_ok=True)
                path.write_bytes(original)
            reverted.append(path)
        return sorted(reverted)
