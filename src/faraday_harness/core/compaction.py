"""Context compaction: token estimation, tool-output pruning, and LLM summarization.

Two-tier strategy keeps long coding sessions within the model's context budget:
1. Micro-compaction: trims oversized older tool outputs with zero extra API calls.
2. Summary compaction: summarizes older turns (or earlier tool steps in a long turn)
   into a structured handoff message while keeping the most recent exchange intact.
"""

import json
import re

from faraday_harness.core.client import APIError

CHARS_PER_TOKEN = 4
PRUNE_RATIO = 0.65  # start pruning old tool outputs at 65% of context budget
COMPACT_RATIO = 0.80  # trigger LLM summarization at 80% of context budget
DEFAULT_MAX_TRANSCRIPT_CHARS = 24_000

COMPACT_PROMPT = """Summarize this conversation so another coding assistant can seamlessly continue.
Include:
1. The user's goal, constraints, and requirements.
2. Files inspected, created, or modified (exact paths and key changes).
3. Important command/test results, bugs found, and decisions made.
4. Remaining next steps or open questions.
Be concise, factual, and concrete. Do not use emojis."""

_RATE_LIMIT = re.compile(
    r"HTTP 429\b|rate[ _-]?limit|(?:tokens|requests) per (?:minute|day)|\b(?:TPM|RPM|TPD|RPD)\b",
    re.IGNORECASE,
)

_DAILY_OR_REQUEST_LIMIT = re.compile(
    r"\b(?:per day|TPD|RPD|requests per (?:minute|hour|day)|RPM)\b",
    re.IGNORECASE,
)
_LIMIT_NUMBER = re.compile(r"\blimit[: ]+([\d,]*\d)", re.IGNORECASE)
_REQUESTED_NUMBER = re.compile(r"\brequested[: ]+([\d,]*\d)", re.IGNORECASE)

_OVERFLOW_PATTERNS = re.compile(
    r"HTTP 413|context[_\s-]?length|maximum context|too many tokens|request too large|"
    r"reduce the length of the messages|context (?:window|limit)",
    re.IGNORECASE,
)


def estimate_message_tokens(message: dict) -> int:
    """Estimate token count for a single chat message without external tokenizers."""
    chars = len(str(message.get("content") or ""))
    for call in message.get("tool_calls") or ():
        fn = call.get("function") or {}
        chars += len(str(fn.get("name") or "")) + len(str(fn.get("arguments") or "")) + 20
    return max(1, (chars + CHARS_PER_TOKEN - 1) // CHARS_PER_TOKEN + 4)


def estimate_tools_tokens(tools: list[dict] | None) -> int:
    """Estimate token overhead for JSON tool schemas attached to every chat request."""
    if not tools:
        return 0
    chars = len(json.dumps(tools, separators=(",", ":")))
    return max(1, (chars + CHARS_PER_TOKEN - 1) // CHARS_PER_TOKEN)


def estimate_tokens(
    messages: list[dict], *, extra_text: str = "", tools: list[dict] | None = None
) -> int:
    """Estimate total tokens across messages plus optional system prompt and tool schemas."""
    total = sum(estimate_message_tokens(m) for m in messages)
    if extra_text:
        total += max(1, (len(extra_text) + CHARS_PER_TOKEN - 1) // CHARS_PER_TOKEN)
    if tools:
        total += estimate_tools_tokens(tools)
    return total


def is_oversized_tpm_error(message: str) -> bool:
    """Return True if a rate-limit error shows one request exceeds the entire TPM limit."""
    if _DAILY_OR_REQUEST_LIMIT.search(message):
        return False
    limit_match = _LIMIT_NUMBER.search(message)
    req_match = _REQUESTED_NUMBER.search(message)
    if not limit_match or not req_match:
        return False
    limit = int(limit_match[1].replace(",", ""))
    requested = int(req_match[1].replace(",", ""))
    return limit > 0 and requested > limit


def is_context_overflow(error: Exception) -> bool:
    """Return True if an API error looks like a context-length or payload-size overflow."""
    message = str(error)
    if message.startswith("HTTP 413:"):
        return True  # The individual request is too large even with a fresh quota.
    if is_oversized_tpm_error(message):
        return True  # Single request exceeds the model's entire TPM limit; waiting cannot help.
    return not _RATE_LIMIT.search(message) and bool(_OVERFLOW_PATTERNS.search(message))


def prune_tool_outputs(
    messages: list[dict], *, keep_recent: int = 6, max_chars: int = 400
) -> list[dict]:
    """Return a copy of messages with oversized older tool results replaced by short stubs."""
    cutoff = max(0, len(messages) - keep_recent)
    pruned: list[dict] = []
    for index, msg in enumerate(messages):
        if index < cutoff and msg.get("role") == "tool":
            content = str(msg.get("content", ""))
            if len(content) > max_chars:
                first_line = content.splitlines()[0][:120] if content.splitlines() else ""
                summary = f"[pruned earlier tool output ({len(content)} chars): {first_line}]"
                pruned.append({**msg, "content": summary})
                continue
        pruned.append(msg)
    return pruned


def _safe_cut_points(messages: list[dict]) -> list[int]:
    """Return indices where splitting never separates assistant tool_calls from tool replies."""
    points: list[int] = []
    for index in range(1, len(messages)):
        role = messages[index].get("role")
        if role in ("user", "assistant"):
            points.append(index)
    return points


def _find_cut(messages: list[dict], keep_recent: int) -> int:
    """Choose a safe split index, preferring a user-message boundary when available."""
    if len(messages) <= keep_recent:
        return 0
    target = len(messages) - keep_recent
    # Prefer cutting right before a user message.
    for index in range(target, 0, -1):
        if messages[index].get("role") == "user":
            return index
    # Fall back to any safe assistant boundary (supports mid-turn compaction in long tool loops).
    for index in reversed(_safe_cut_points(messages)):
        if index <= target:
            return index
    return 0


def _build_transcript(older: list[dict], max_chars: int) -> str:
    """Render older messages into a bounded plain-text transcript for summarization."""
    parts: list[str] = []
    for msg in older:
        role = str(msg.get("role", "unknown")).upper()
        content = str(msg.get("content", "")).strip()
        if msg.get("tool_calls"):
            called = ", ".join(
                f"{c['function']['name']}({str(c['function'].get('arguments', ''))[:80]})"
                for c in msg["tool_calls"]
            )
            content = f"{content}\n[called tools: {called}]".strip()
        if content:
            parts.append(f"{role}: {content[:2000]}")
    transcript = "\n\n".join(parts)
    if len(transcript) > max_chars:
        head = max_chars // 3
        tail = max_chars - head
        omitted = len(transcript) - head - tail
        transcript = (
            f"{transcript[:head]}\n\n[... {omitted} characters omitted ...]\n\n"
            f"{transcript[-tail:]}"
        )
    return transcript


def _wrap_summary(summary_text: str, recent: list[dict]) -> list[dict]:
    """Combine a summary handoff with recent messages while preserving valid role alternation."""
    summary_msg = {"role": "user", "content": f"[Earlier conversation summary]\n{summary_text}"}
    if recent and recent[0].get("role") == "assistant":
        return [summary_msg, *recent]
    ack = {"role": "assistant", "content": "Understood. I have the context from earlier."}
    return [summary_msg, ack, *recent]


def compact_messages(
    client,
    model: str,
    messages: list[dict],
    *,
    keep_recent: int = 4,
    focus: str = "",
    max_transcript_chars: int = DEFAULT_MAX_TRANSCRIPT_CHARS,
) -> tuple[list[dict], str]:
    """Summarize older messages via the model, keeping the most recent exchange intact."""
    if not messages:
        return [], "Nothing to compact."

    before_tokens = estimate_tokens(messages)
    cut = _find_cut(messages, keep_recent)
    if cut == 0:
        pruned = prune_tool_outputs(messages, keep_recent=2)
        if pruned == messages:
            return list(messages), "Conversation is already short; nothing to compact."
        after_tokens = estimate_tokens(pruned)
        return (
            pruned,
            f"Pruned large tool outputs (~{before_tokens:,} -> ~{after_tokens:,} tokens).",
        )

    older = prune_tool_outputs(messages[:cut], keep_recent=0, max_chars=800)
    recent = messages[cut:]
    transcript = _build_transcript(older, max_transcript_chars)

    system_prompt = COMPACT_PROMPT
    if focus.strip():
        system_prompt += f"\n\nExtra focus requested by the user: {focus.strip()}"

    summary_request = [
        {"role": "system", "content": system_prompt},
        {"role": "user", "content": transcript},
    ]
    reply = client.chat(model, summary_request, [], lambda _text: None)
    summary_text = reply.text.strip() or "(empty summary)"
    compacted = _wrap_summary(summary_text, recent)
    after_tokens = estimate_tokens(compacted)
    summary_note = (
        f"Compacted {len(messages)} messages down to {len(compacted)} "
        f"(~{before_tokens:,} -> ~{after_tokens:,} tokens)."
    )
    return compacted, summary_note


def _build_local_trim(pruned: list[dict], cut: int) -> list[dict]:
    notice = (
        f"[Earlier {cut} messages were trimmed locally to stay within the context limit. "
        "Re-read files if you need details from earlier in the session.]"
    )
    return _wrap_summary(notice, pruned[cut:])


def emergency_trim(
    messages: list[dict], *, keep_recent: int = 2, max_tokens: int | None = None
) -> list[dict]:
    """Local compaction without an API call (used on overflow fallback and tight-TPM models)."""
    pruned = prune_tool_outputs(messages, keep_recent=keep_recent, max_chars=250)
    cut = _find_cut(pruned, keep_recent)
    if cut == 0:
        return pruned
    result = _build_local_trim(pruned, cut)
    if max_tokens is not None and estimate_tokens(result) > max_tokens:
        for later_cut in _safe_cut_points(pruned):
            if later_cut <= cut:
                continue
            tighter = prune_tool_outputs(
                pruned, keep_recent=max(1, len(pruned) - later_cut), max_chars=250
            )
            result = _build_local_trim(tighter, later_cut)
            if estimate_tokens(result) <= max_tokens:
                break
    return result


def auto_compact(
    client,
    model: str,
    messages: list[dict],
    *,
    system_text: str = "",
    tools: list[dict] | None = None,
    max_context_tokens: int = 64_000,
    last_prompt_tokens: int = 0,
    force: bool = False,
    prefer_local: bool = False,
) -> tuple[list[dict], str | None]:
    """Automatically prune or summarize when context approaches max_context_tokens.

    Returns (updated_messages, note_or_None). Only payload overflows trigger emergency trimming.
    """
    if not messages or max_context_tokens <= 0:
        return list(messages), None

    overhead_tokens = estimate_tokens([], extra_text=system_text, tools=tools)
    estimated = estimate_tokens(messages, extra_text=system_text, tools=tools)
    current_tokens = max(estimated, last_prompt_tokens)
    prune_limit = int(max_context_tokens * PRUNE_RATIO)
    compact_limit = int(max_context_tokens * COMPACT_RATIO)

    if not force and current_tokens < prune_limit:
        return list(messages), None

    # Tier 1: zero-cost tool output pruning.
    working = prune_tool_outputs(messages, keep_recent=3)
    after_prune = estimate_tokens(working, extra_text=system_text, tools=tools)
    if (force or after_prune >= compact_limit) and messages[-1].get("role") == "user":
        # Earlier turns' tool results are historical once the user asks a new question.
        working = prune_tool_outputs(working, keep_recent=1, max_chars=250)
        after_prune = estimate_tokens(working, extra_text=system_text, tools=tools)
    pruned_changed = working != messages
    if not force and after_prune < compact_limit:
        if pruned_changed:
            return (
                working,
                f"auto-pruned earlier tool outputs (~{estimated:,} -> ~{after_prune:,} tokens)",
            )
        return list(messages), None
    if force and pruned_changed and after_prune < compact_limit and after_prune * 100 <= estimated * 80:
        return (
            working,
            f"auto-pruned earlier tool outputs (~{estimated:,} -> ~{after_prune:,} tokens)",
        )

    target_msg_tokens = max(200, compact_limit - overhead_tokens)

    # On tight-TPM models, avoid burning half the per-minute token quota on a summary call.
    if prefer_local:
        trimmed = emergency_trim(working, keep_recent=2, max_tokens=target_msg_tokens)
        if trimmed == messages:
            return list(messages), None
        after_trim = estimate_tokens(trimmed, extra_text=system_text, tools=tools)
        return (
            trimmed,
            (
                f"auto-trimmed context locally ({len(messages)} -> {len(trimmed)} messages, "
                f"~{estimated:,} -> ~{after_trim:,} tokens)"
            ),
        )

    # Tier 2: LLM summary compaction (with safe local fallback if API fails).
    max_transcript_chars = min(
        DEFAULT_MAX_TRANSCRIPT_CHARS,
        max(2_000, int(max_context_tokens * CHARS_PER_TOKEN * 0.55)),
    )
    try:
        compacted, note = compact_messages(
            client,
            model,
            working,
            keep_recent=4,
            max_transcript_chars=max_transcript_chars,
        )
    except APIError as error:
        if not is_context_overflow(error):
            raise
        trimmed = emergency_trim(working, keep_recent=2, max_tokens=target_msg_tokens)
        if trimmed == messages:
            return list(messages), None
        return trimmed, f"auto-trimmed context locally ({len(messages)} -> {len(trimmed)} messages)"

    if compacted == messages:
        if force:
            trimmed = emergency_trim(working, keep_recent=2, max_tokens=target_msg_tokens)
            if trimmed != messages:
                return (
                    trimmed,
                    f"auto-trimmed context locally ({len(messages)} -> {len(trimmed)} messages)",
                )
        return list(messages), None
    # Avoid discarding conversation details for negligible estimated savings.
    if estimate_tokens(compacted) * 100 > estimate_tokens(messages) * 95:
        return list(messages), None
    return compacted, f"auto-compacted: {note}"
