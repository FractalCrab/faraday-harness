"""File creation and editing tools with unified diff previews and mismatch hints."""

import difflib
from pathlib import Path

from faraday_harness.tools.paths import shown
from faraday_harness.tools.registry import tool


def diff(path, before: str, after: str) -> str:
    lines = difflib.unified_diff(
        before.splitlines(), after.splitlines(), f"{path} (now)", f"{path} (new)", lineterm=""
    )
    return "\n".join(lines) or f"{path}: no visible change"


def _match_line_numbers(text: str, needle: str) -> list[int]:
    """Return 1-based starting line numbers for every non-overlapping match of needle."""
    lines: list[int] = []
    start = 0
    while True:
        pos = text.find(needle, start)
        if pos == -1:
            break
        lines.append(text.count("\n", 0, pos) + 1)
        start = pos + max(len(needle), 1)
    return lines


def _near_match_hint(text: str, old_text: str) -> str:
    """Find a whitespace-stripped near match to help the model recover quickly."""
    target_lines = [line.strip() for line in old_text.splitlines() if line.strip()]
    if not target_lines:
        return ""
    file_lines = text.splitlines()
    first = target_lines[0]
    candidates = [i + 1 for i, line in enumerate(file_lines) if line.strip() == first]
    if not candidates:
        candidates = [i + 1 for i, line in enumerate(file_lines) if first in line]
    if not candidates:
        return ""
    shown_lines = ", ".join(str(n) for n in candidates[:5])
    suffix = "…" if len(candidates) > 5 else ""
    return f" (near match near line {shown_lines}{suffix}; check exact whitespace/indentation)"


def apply_edit_text(
    filename: str, before: str, old_text: str, new_text: str, *, replace_all: bool = False
) -> tuple[str, int]:
    """Apply a single text replacement in memory, raising informative errors on mismatch."""
    if not old_text:
        raise ValueError(f"old_text must be non-empty when editing {filename}")
    count = before.count(old_text)
    if count == 0:
        hint = _near_match_hint(before, old_text)
        raise ValueError(
            f"old_text must match exactly once in {filename}, found 0 matches{hint}"
        )
    if count > 1 and not replace_all:
        line_nums = ", ".join(str(n) for n in _match_line_numbers(before, old_text)[:10])
        raise ValueError(
            f"old_text must match exactly once in {filename}, found {count} matches "
            f"at lines {line_nums}; add surrounding context or pass replace_all=true"
        )
    return before.replace(old_text, new_text), count


def edited(path: Path, old_text: str, new_text: str, *, replace_all: bool = False):
    """Return (before, after, count) for a single file edit."""
    # newline="" keeps Windows line endings as they are.
    with path.open(encoding="utf-8", newline="") as f:
        before = f.read()
    after, count = apply_edit_text(path.name, before, old_text, new_text, replace_all=replace_all)
    return before, after, count


def multi_edited(path: Path, edits: list) -> tuple[str, str]:
    """Apply a sequence of {old_text, new_text, replace_all?} edits atomically in memory."""
    if not isinstance(edits, list) or not edits:
        raise ValueError("edits must be a non-empty list of {old_text, new_text} objects")
    with path.open(encoding="utf-8", newline="") as f:
        before = f.read()
    current = before
    for index, item in enumerate(edits, 1):
        if not isinstance(item, dict) or "old_text" not in item or "new_text" not in item:
            raise ValueError(f"edit #{index} must be an object with 'old_text' and 'new_text'")
        try:
            current, _ = apply_edit_text(
                path.name,
                current,
                str(item["old_text"]),
                str(item["new_text"]),
                replace_all=bool(item.get("replace_all", False)),
            )
        except ValueError as e:
            raise ValueError(f"edit #{index} failed: {e}") from None
    return before, current


def preview_write(root: Path, path: Path, content: str) -> str:
    before = path.read_text(encoding="utf-8", errors="replace") if path.exists() else ""
    return diff(shown(root, path), before, content)


def preview_edit(
    root: Path, path: Path, old_text: str, new_text: str, replace_all: bool = False
) -> str:
    before, after, _ = edited(path, old_text, new_text, replace_all=replace_all)
    return diff(shown(root, path), before, after)


def preview_multi_edit(root: Path, path: Path, edits: list) -> str:
    before, after = multi_edited(path, edits)
    return diff(shown(root, path), before, after)


@tool(
    "Create or overwrite a text file, creating missing directories. Use edit_file for partial edits.",
    approval=True,
    category="edit",
    preview=preview_write,
    path="Relative, absolute or ~/ path. Outside paths trigger approval automatically.",
    content="Full file content",
)
def write_file(root: Path, path: Path, content: str) -> str:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(content, encoding="utf-8", newline="")
    return f"Wrote {len(content)} characters to {shown(root, path)}"


@tool(
    "Replace exact text in a file. Set replace_all=true to replace every occurrence.",
    approval=True,
    category="edit",
    preview=preview_edit,
    path="File path",
    old_text="Exact text to replace (must occur once unless replace_all is true)",
    new_text="Replacement text",
    replace_all="Replace all occurrences when true (default false)",
)
def edit_file(
    root: Path, path: Path, old_text: str, new_text: str, replace_all: bool = False
) -> str:
    _, after, count = edited(path, old_text, new_text, replace_all=replace_all)
    path.write_text(after, encoding="utf-8", newline="")
    if count > 1:
        return f"Edited {shown(root, path)} ({count} replacements)"
    return f"Edited {shown(root, path)}"


@tool(
    "Apply multiple ordered edits to one file atomically in a single step.",
    approval=True,
    category="edit",
    preview=preview_multi_edit,
    param_schemas={
        "edits": {
            "type": "array",
            "items": {
                "type": "object",
                "properties": {
                    "old_text": {"type": "string", "description": "Exact text to replace"},
                    "new_text": {"type": "string", "description": "Replacement text"},
                    "replace_all": {
                        "type": "boolean",
                        "description": "Replace all matches of old_text when true",
                    },
                },
                "required": ["old_text", "new_text"],
            },
        }
    },
    path="File path",
    edits="Ordered list of {old_text, new_text, replace_all?} edits",
)
def multi_edit(root: Path, path: Path, edits: list) -> str:
    _, after = multi_edited(path, edits)
    path.write_text(after, encoding="utf-8", newline="")
    return f"Applied {len(edits)} edits to {shown(root, path)}"
