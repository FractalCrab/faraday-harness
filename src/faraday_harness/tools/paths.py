"""Path safety, display formatting, and .gitignore-aware directory walking."""

import fnmatch
import os
from pathlib import Path

SKIP_DIRS = {"node_modules", "__pycache__", "venv", ".venv", "dist", "build", "target"}


def resolve_path(root: Path, raw_path: str) -> tuple[Path, bool]:
    """Resolve raw_path against root and report whether it lies outside root."""
    resolved = (root / Path(raw_path).expanduser()).resolve()
    return resolved, not resolved.is_relative_to(root)


def shown(root: Path, path: Path) -> Path:
    """Shorten a path for display when it is inside the root folder."""
    return path.relative_to(root) if path.is_relative_to(root) else path


def load_gitignore(root: Path) -> list[str]:
    """Read ignore patterns from root/.gitignore if present."""
    gitignore = root / ".gitignore"
    if not gitignore.is_file():
        return []
    try:
        lines = gitignore.read_text(encoding="utf-8", errors="replace").splitlines()
    except OSError:
        return []
    patterns: list[str] = []
    for raw in lines:
        line = raw.strip()
        if not line or line.startswith("#"):
            continue
        patterns.append(line)
    return patterns


def is_ignored(rel_posix: str, is_dir: bool, patterns: list[str]) -> bool:
    """Match a POSIX relative path against .gitignore-style patterns."""
    if not patterns:
        return False
    ignored = False
    name = rel_posix.rsplit("/", 1)[-1]
    for pattern in patterns:
        negated = pattern.startswith("!")
        pat = pattern[1:] if negated else pattern
        dir_only = pat.endswith("/")
        if dir_only:
            pat = pat.rstrip("/")
        if not pat:
            continue
        anchored = pat.startswith("/")
        if anchored:
            pat = pat.lstrip("/")

        if dir_only and not is_dir:
            # Directory rules also ignore everything underneath that directory.
            parts = rel_posix.split("/")[:-1]
            if anchored:
                matched = any(
                    fnmatch.fnmatch("/".join(parts[: i + 1]), pat) for i in range(len(parts))
                )
            else:
                matched = any(fnmatch.fnmatch(part, pat) for part in parts)
        elif "/" in pat or anchored:
            matched = fnmatch.fnmatch(rel_posix, pat)
        else:
            matched = fnmatch.fnmatch(name, pat)

        if matched:
            ignored = not negated
    return ignored


def walk_files(
    start: Path,
    *,
    limit: Path | None = None,
    ignore_patterns: list[str] | None = None,
):
    """Yield non-ignored files under start, respecting symlink boundaries."""
    patterns = ignore_patterns if ignore_patterns is not None else load_gitignore(start)
    for folder, dirs, files in os.walk(start):
        folder_path = Path(folder)
        kept_dirs = []
        for d in sorted(dirs):
            if d in SKIP_DIRS or d.startswith("."):
                continue
            rel = (folder_path / d).relative_to(start).as_posix()
            if is_ignored(rel, True, patterns):
                continue
            kept_dirs.append(d)
        dirs[:] = kept_dirs

        for name in sorted(files):
            file_path = folder_path / name
            rel = file_path.relative_to(start).as_posix()
            if is_ignored(rel, False, patterns):
                continue
            if limit is not None:
                try:
                    resolved = file_path.resolve()
                except OSError:
                    continue
                if not resolved.is_relative_to(limit) or not file_path.is_file():
                    continue
            elif not file_path.is_file():
                continue
            yield file_path


def list_workspace_files(root: Path, max_files: int = 500) -> list[str]:
    """Return relative POSIX paths of non-ignored workspace files (for completion/context)."""
    found: list[str] = []
    for path in walk_files(root, limit=root):
        found.append(path.relative_to(root).as_posix())
        if len(found) >= max_files:
            break
    return found
