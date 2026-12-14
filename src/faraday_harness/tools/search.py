"""Code search tool with ripgrep acceleration and pure-Python fallback."""

import fnmatch
import re
import shutil
import subprocess
from pathlib import Path

from faraday_harness.tools.paths import SKIP_DIRS, is_ignored, load_gitignore, shown, walk_files
from faraday_harness.tools.registry import tool

MAX_MATCHES = 200
MAX_CONTEXT_LINES = 5
RG_TIMEOUT = 15


def _matches_file_glob(rel_posix: str, glob_pattern: str) -> bool:
    if not glob_pattern:
        return True
    name = rel_posix.rsplit("/", 1)[-1]
    if "/" not in glob_pattern:
        return fnmatch.fnmatch(name, glob_pattern)
    if glob_pattern.startswith("**/") and fnmatch.fnmatch(rel_posix, glob_pattern[3:]):
        return True
    return fnmatch.fnmatch(rel_posix, glob_pattern)


def _search_with_rg(
    root: Path,
    pattern: str,
    target: Path,
    limit: Path,
    *,
    glob: str,
    ignore_case: bool,
    context_lines: int,
) -> str | None:
    """Run ripgrep with strict no-follow safety. Returns None to trigger Python fallback."""
    rg = shutil.which("rg")
    if not rg:
        return None
    cmd = [
        rg,
        "--no-follow",
        "--line-number",
        "--no-heading",
        "--with-filename",
        "--color=never",
        "--no-require-git",
        "--max-columns=200",
        "--max-columns-preview",
    ]
    for skipped in sorted(SKIP_DIRS):
        cmd.extend(["-g", f"!{skipped}/"])
    if ignore_case:
        cmd.append("-i")
    if glob:
        cmd.extend(["-g", glob])
    if context_lines > 0:
        cmd.extend(["-C", str(context_lines)])
    cmd.extend(["--", pattern, str(target)])
    try:
        proc = subprocess.run(
            cmd,
            cwd=target,
            capture_output=True,
            text=True,
            errors="replace",
            timeout=RG_TIMEOUT,
            check=False,
        )
    except (OSError, subprocess.TimeoutExpired):
        return None
    if proc.returncode == 1:
        return "No matches"
    if proc.returncode != 0:
        # Exit code 2 includes regex features rg does not support; fall back to Python re.
        return None

    ignore_root = root if target.is_relative_to(root) else target
    ignore_patterns = load_gitignore(ignore_root)
    results: list[str] = []
    match_count = 0
    for raw_line in proc.stdout.splitlines():
        if raw_line == "--":
            if results and results[-1] != "--":
                results.append("--")
            continue
        parsed = re.match(r"^(.*?)([:-])(\d+)\2(.*)$", raw_line)
        if not parsed:
            continue
        file_str, sep, line_no, content = parsed.groups()
        file_path = Path(file_str)
        if not file_path.is_absolute():
            file_path = target / file_path
        try:
            resolved = file_path.resolve()
        except OSError:
            continue
        if not resolved.is_relative_to(limit):
            continue
        if ignore_patterns and resolved.is_relative_to(ignore_root):
            rel = resolved.relative_to(ignore_root).as_posix()
            if is_ignored(rel, False, ignore_patterns):
                continue
        results.append(f"{shown(root, resolved)}:{line_no}{sep} {content.strip()[:200]}")
        if sep == ":":
            match_count += 1
            if match_count == MAX_MATCHES:
                return "\n".join(results) + f"\n[stopped at {MAX_MATCHES} matches]"
    while results and results[-1] == "--":
        results.pop()
    return "\n".join(results) or "No matches"


def _search_python(
    root: Path,
    pattern: str,
    target: Path,
    limit: Path,
    *,
    glob: str,
    ignore_case: bool,
    context_lines: int,
) -> str:
    flags = re.IGNORECASE if ignore_case else 0
    regex = re.compile(pattern, flags)
    ignore = load_gitignore(root) if target.is_relative_to(root) else load_gitignore(target)
    files = [target] if target.is_file() else walk_files(target, limit=limit, ignore_patterns=ignore)

    output: list[str] = []
    match_count = 0
    for file in files:
        if not file.resolve().is_relative_to(limit) or not file.is_file():
            continue
        if glob and not target.is_file():
            rel = file.relative_to(target).as_posix()
            if not _matches_file_glob(rel, glob):
                continue
        try:
            lines = file.read_text(encoding="utf-8").splitlines()
        except (OSError, UnicodeDecodeError):
            continue  # unreadable or binary

        matched_indices = [i for i, line in enumerate(lines) if regex.search(line)]
        if not matched_indices:
            continue

        display_path = shown(root, file)
        if context_lines == 0:
            for idx in matched_indices:
                output.append(f"{display_path}:{idx + 1}: {lines[idx].strip()[:200]}")
                match_count += 1
                if match_count == MAX_MATCHES:
                    return "\n".join(output) + f"\n[stopped at {MAX_MATCHES} matches]"
            continue

        matched_set = set(matched_indices)
        emitted: set[int] = set()
        for idx in matched_indices:
            start = max(0, idx - context_lines)
            end = min(len(lines) - 1, idx + context_lines)
            if emitted and start > max(emitted) + 1:
                output.append("--")
            for pos in range(start, end + 1):
                if pos in emitted:
                    continue
                emitted.add(pos)
                sep = ":" if pos in matched_set else "-"
                output.append(f"{display_path}:{pos + 1}{sep} {lines[pos].strip()[:200]}")
            match_count += 1
            if match_count == MAX_MATCHES:
                return "\n".join(output) + f"\n[stopped at {MAX_MATCHES} matches]"
    return "\n".join(output) or "No matches"


@tool(
    "Search file contents with a regular expression. Returns path:line: text.",
    pattern="Regular expression to search for",
    path="File or folder to search, default is the working directory",
    glob="Optional file glob filter such as '*.py' or 'tests/*.py'",
    ignore_case="Case-insensitive search when true (default false)",
    context_lines="Lines of context before and after each match, 0-5 (default 0)",
)
def search_files(
    root: Path,
    pattern: str,
    path: Path = ".",
    glob: str = "",
    ignore_case: bool = False,
    context_lines: int = 0,
) -> str:
    if not path.exists():
        raise FileNotFoundError(path)
    context = max(0, min(context_lines, MAX_CONTEXT_LINES))
    # Skip symlinks that lead out of the area the user agreed to.
    limit = root if path.is_relative_to(root) else path
    if path.is_dir():
        rg_result = _search_with_rg(
            root,
            pattern,
            path,
            limit,
            glob=glob,
            ignore_case=ignore_case,
            context_lines=context,
        )
        if rg_result is not None:
            return rg_result
    return _search_python(
        root,
        pattern,
        path,
        limit,
        glob=glob,
        ignore_case=ignore_case,
        context_lines=context,
    )
