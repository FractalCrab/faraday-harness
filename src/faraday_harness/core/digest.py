"""A factual record of older messages, kept when they are dropped. Needs no model call.

The record is plain text inside one message, so the next compaction can read it back and
add to it. Page and file contents never go in: only what was asked, done and answered.
"""

import json
import re
from dataclasses import dataclass, field

PREFIX = "[Earlier conversation summary]"
HINT = "Older messages were removed to save space. Read files again if you need their contents."
CURRENT = "== The user's current request, still in progress =="
ACK = "Understood. I have the context from earlier."
DEFAULT_MAX_CHARS = 4_000

REQUESTS, CHANGED, COMMANDS = "User requests", "Files changed", "Commands run"
PAGES, READ, ANSWERS = "Pages and searches", "Files read", "Answers given"
SECTIONS = (REQUESTS, CHANGED, COMMANDS, PAGES, READ, ANSWERS)
# What to give up when space is short: (section, how many recent items to keep). Long
# requests are shortened between the two steps, before any request is dropped.
DROP_FIRST = ((READ, 0), (PAGES, 2), (ANSWERS, 2), (COMMANDS, 4))
DROP_NEXT = ((ANSWERS, 0), (PAGES, 0), (COMMANDS, 1), (REQUESTS, 1), (CHANGED, 5))
SHORT_ITEM = 120

_HEADING = re.compile(r"^== (.+) ==$")
_COMMAND = re.compile(r"^(`.*`) -> (.*)$")
_PRUNED = re.compile(r"^\[pruned earlier tool output \(\d+ chars\): (.*)\]$", re.DOTALL)
_PROBLEM = re.compile(r"\bFAILED\b|\b\w*(?:Error|Exception)\b|\berror:")


@dataclass
class Facts:
    notes: str = ""  # a summary written by a model, if there was one
    current: str = ""  # the request being worked on, word for word
    items: dict[str, dict[str, str]] = field(default_factory=lambda: {s: {} for s in SECTIONS})

    def add(self, section: str, item: str, detail: str = "") -> None:
        self.items[section].pop(item, None)  # a repeat moves to the end
        self.items[section][item] = detail

    def finish_request(self) -> None:
        if self.current:
            self.add(REQUESTS, one_line(self.current, 400))
            self.current = ""


def one_line(text: str, limit: int) -> str:
    text = " ".join(str(text).split())
    return text if len(text) <= limit else text[: limit - 3] + "..."


def stub(content: str) -> str:
    """Shorten a tool result to its first line and the line most likely to matter."""
    lines = [line for line in content.splitlines() if line.strip()]
    if not lines:
        return f"[pruned earlier tool output ({len(content)} chars): ]"
    key = next((line for line in reversed(lines) if _PROBLEM.search(line)), lines[-1])
    text = one_line(lines[0], 120)
    if key is not lines[0]:
        text += f" ... {one_line(key, 120)}"
    return f"[pruned earlier tool output ({len(content)} chars): {text}]"


def is_stub(content: str) -> bool:
    return bool(_PRUNED.match(content))


def _command_result(output: str) -> str:
    if output.startswith("The user declined"):
        return "declined by the user"
    match = _PRUNED.match(output) or _PRUNED.match(stub(output))
    first, _, key = match[1].partition(" ... ")
    if first == "exit code 0":
        return "ok"
    return f"{first}: {key}" if key else first


def _record_call(facts: Facts, function: dict, output: str) -> None:
    name = function.get("name")
    try:
        args = json.loads(function.get("arguments") or "{}")
    except ValueError:
        return
    if not isinstance(args, dict):
        return
    if name == "run_shell":
        command = one_line(args.get("command", ""), 160)
        facts.add(COMMANDS, f"`{command}`", one_line(_command_result(output), 200))
        return
    if output.startswith(("Error:", "The user declined")):
        return
    if name in ("write_file", "edit_file", "multi_edit"):
        facts.add(CHANGED, one_line(args.get("path", ""), 200))
    elif name == "read_file":
        facts.add(READ, one_line(args.get("path", ""), 200))
    elif name in ("web_fetch", "web_search"):
        facts.add(PAGES, one_line(args.get("url") or args.get("query") or "", 200))


def _read_back(facts: Facts, text: str) -> None:
    """Load the facts from an earlier digest."""
    text, _, current = text.removeprefix(PREFIX).partition(f"\n{CURRENT}\n")
    section, notes = None, []
    for line in text.splitlines():
        heading = _HEADING.match(line)
        if heading and heading[1] in SECTIONS:
            section = heading[1]
        elif section is None:
            if line != HINT:
                notes.append(line)
        elif line.startswith("- "):
            command = _COMMAND.match(line[2:]) if section == COMMANDS else None
            facts.add(section, *(command.groups() if command else (line[2:],)))
    facts.notes = "\n".join(notes).strip()
    facts.current = current


def is_record(message: dict) -> bool:
    content = str(message.get("content") or "")
    return message.get("role") == "user" and content.startswith(PREFIX)


def is_request(message: dict) -> bool:
    return message.get("role") == "user" and not is_record(message)


def _collect(older: list[dict]) -> Facts:
    facts = Facts()
    calls: dict[str, dict] = {}
    for message in older:
        role, content = message.get("role"), str(message.get("content") or "")
        if is_request(message):
            facts.finish_request()
            facts.current = content
        elif role == "user":
            _read_back(facts, content)
        elif role == "tool":
            if function := calls.pop(message.get("tool_call_id"), None):
                _record_call(facts, function, content)
        elif message.get("tool_calls"):
            calls = {call.get("id"): call.get("function") or {} for call in message["tool_calls"]}
        elif content.strip() and content != ACK:
            facts.add(ANSWERS, one_line(content, 250))
    return facts


def _render(facts: Facts) -> str:
    parts = [PREFIX, HINT]
    if facts.notes:
        parts.append(facts.notes)
    for section in SECTIONS:
        if items := facts.items[section]:
            parts.append(f"== {section} ==")
            parts += [f"- {i}{f' -> {detail}' if detail else ''}" for i, detail in items.items()]
    if facts.current:
        parts += [CURRENT, facts.current]
    return "\n".join(parts)


def _drop(facts: Facts, order: tuple, max_chars: int) -> None:
    for section, keep in order:
        items = facts.items[section]
        # The first request usually holds the goal and the rules, so it is never dropped.
        first = 1 if section == REQUESTS else 0
        while len(items) > keep + first and len(_render(facts)) > max_chars:
            del items[list(items)[first]]


def _shorten_requests(facts: Facts, max_chars: int, *, skip: int) -> None:
    if len(_render(facts)) > max_chars:
        requests = list(facts.items[REQUESTS])
        short = requests[:skip] + [one_line(r, SHORT_ITEM) for r in requests[skip:]]
        facts.items[REQUESTS] = dict.fromkeys(short, "")


def _shrink(facts: Facts, max_chars: int) -> str:
    _drop(facts, DROP_FIRST, max_chars)
    _shorten_requests(facts, max_chars, skip=1)
    _drop(facts, DROP_NEXT, max_chars)
    _shorten_requests(facts, max_chars, skip=0)
    text = _render(facts)
    for name in ("notes", "current"):
        if (extra := len(text) - max_chars) > 0 and (value := getattr(facts, name)):
            setattr(facts, name, value[: max(len(value) - extra - 4, 200)] + " ...")
            text = _render(facts)
    return text


def build(
    older: list[dict], recent: list[dict], *, notes: str = "", max_chars: int = DEFAULT_MAX_CHARS
) -> str:
    """Describe the older messages in at most about max_chars, given those that are kept."""
    facts = _collect(older)
    if notes:
        facts.notes = notes
    if any(is_request(message) for message in recent):
        facts.finish_request()
    return _shrink(facts, max_chars)
