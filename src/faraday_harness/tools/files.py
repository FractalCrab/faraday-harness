"""Read-only file inspection and discovery tools."""

import fnmatch
from pathlib import Path

from faraday_harness.tools.paths import load_gitignore, shown, walk_files
from faraday_harness.tools.registry import tool

MAX_FILES = 200


@tool("List a folder.", path="Folder path, default is the working directory")
def list_files(root: Path, path: str = ".") -> str:
    entries = sorted(path.iterdir())
    return "\n".join(e.name + ("/" if e.is_dir() else "") for e in entries) or "(empty)"


@tool(
    "Read a text file with 1-based line numbers (`line: text`). "
    "Use start_line and end_line to read a specific slice.",
    truncate="read",
    path="File path",
    start_line="First line to read, counted from 1 (default 1)",
    end_line="Last line to read inclusive, or 0 for the rest of the file (default 0)",
)
def read_file(root: Path, path: Path, start_line: int = 1, end_line: int = 0) -> str:
    text = path.read_text(encoding="utf-8", errors="replace")
    if not text:
        return "(empty file)"
    lines = text.splitlines()
    start = max(start_line, 1)
    if start > len(lines):
        return f"(file has {len(lines)} lines; start_line={start} is past end)"
    stop = min(end_line, len(lines)) if end_line > 0 else len(lines)
    if stop < start:
        return f"(empty range: start_line={start} > end_line={stop})"
    selected = lines[start - 1 : stop]
    return "\n".join(f"{number}: {line}" for number, line in enumerate(selected, start))


def _matches_glob(rel_posix: str, pattern: str) -> bool:
    if not pattern or pattern in ("*", "**", "**/*"):
        return True
    name = rel_posix.rsplit("/", 1)[-1]
    if "/" not in pattern:
        return fnmatch.fnmatch(name, pattern)
    # Handle leading **/ so "**/*.py" matches top-level "a.py" too.
    if pattern.startswith("**/") and fnmatch.fnmatch(rel_posix, pattern[3:]):
        return True
    return fnmatch.fnmatch(rel_posix, pattern)


@tool(
    "Recursively find files matching a glob pattern (skips .gitignore and build/cache dirs).",
    pattern="Glob pattern such as '*.py', '**/*.ts', or 'test_*' (default '*')",
    path="Folder to search, default is the working directory",
)
def find_files(root: Path, pattern: str = "*", path: str = ".") -> str:
    if not path.exists():
        raise FileNotFoundError(path)
    if path.is_file():
        return str(shown(root, path))
    limit = root if path.is_relative_to(root) else path
    ignore = load_gitignore(root) if path.is_relative_to(root) else load_gitignore(path)
    matches: list[str] = []
    for file in walk_files(path, limit=limit, ignore_patterns=ignore):
        rel = file.relative_to(path).as_posix()
        if _matches_glob(rel, pattern):
            matches.append(str(shown(root, file)))
            if len(matches) == MAX_FILES:
                return "\n".join(matches) + f"\n[stopped at {MAX_FILES} files]"
    return "\n".join(matches) or "No matching files"
