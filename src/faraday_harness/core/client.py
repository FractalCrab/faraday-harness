"""Talks to Groq or Ollama Cloud over HTTP, with streaming (including reasoning) and retries."""

import http.client
import json
import re
import sys
import time
import urllib.error
import urllib.request
from dataclasses import dataclass, field
from typing import ClassVar

from faraday_harness.config import PROVIDERS

MAX_RETRIES = 4
MAX_WAIT = 60  # seconds; give up rather than wait longer than this
RETRY_CUSHION = 0.3  # seconds added to fractional reset hints to avoid waking slightly early

_DAILY_OR_REQUEST_LIMIT = re.compile(
    r"\b(?:per day|TPD|RPD|requests per (?:minute|hour|day)|RPM)\b",
    re.IGNORECASE,
)
_DAILY_LIMIT = re.compile(r"\b(?:per day|TPD|RPD)\b", re.IGNORECASE)
_TRY_AGAIN_IN = re.compile(r"try again in\s+((?:\d+(?:\.\d+)?(?:ms|[hms]))+)", re.IGNORECASE)
_DURATION_PART = re.compile(r"(\d+(?:\.\d+)?)(ms|[hms])", re.IGNORECASE)


def _parse_duration(raw: str | None) -> float | None:
    """Parse Go-style durations such as '16.45s', '1m2.5s', or '450ms' into seconds."""
    if not raw:
        return None
    parts = _DURATION_PART.findall(raw.strip())
    if not parts:
        return None
    total = 0.0
    for amount, unit in parts:
        value = float(amount)
        unit_lower = unit.lower()
        if unit_lower == "ms":
            total += value / 1000.0
        elif unit_lower == "s":
            total += value
        elif unit_lower == "m":
            total += value * 60.0
        elif unit_lower == "h":
            total += value * 3600.0
    return total


def _extract_int(detail: str, label: str) -> int | None:
    match = re.search(rf"\b{label}[: ]+([\d,]*\d)", detail, re.IGNORECASE)
    if not match:
        return None
    return int(match[1].replace(",", ""))


def _extract_tpm_limit(detail: str, status_code: int) -> int | None:
    """Extract a tokens-per-minute ceiling from a Groq 413 or 429 error body."""
    if _DAILY_OR_REQUEST_LIMIT.search(detail):
        return None
    if status_code != 413 and not re.search(r"\btokens per minute\b|\bTPM\b", detail, re.IGNORECASE):
        return None
    limit = _extract_int(detail, "Limit")
    return limit if limit and limit > 0 else None


def _is_oversized_tpm_request(detail: str) -> bool:
    """Return True when a single 429 request exceeds the model's entire TPM limit."""
    if _DAILY_OR_REQUEST_LIMIT.search(detail):
        return False
    limit = _extract_int(detail, "Limit")
    requested = _extract_int(detail, "Requested")
    return bool(limit and requested and requested > limit)


def _retry_wait(headers, detail: str) -> float | None:
    """Choose a retry delay from Retry-After and any more precise reset hint in the response."""
    header_wait = None
    raw_retry = headers.get("retry-after") if headers else None
    if raw_retry is not None:
        try:
            header_wait = max(float(raw_retry), 0.0)
        except (TypeError, ValueError):
            header_wait = None

    hint_wait = None
    if match := _TRY_AGAIN_IN.search(detail):
        hint_wait = _parse_duration(match[1])
    if hint_wait is None and headers:
        reset_header = headers.get("x-ratelimit-reset-tokens") or headers.get(
            "x-ratelimit-reset-requests"
        )
        hint_wait = _parse_duration(reset_header)

    if hint_wait is None:
        return header_wait
    raw_wait = max(header_wait or 0.0, hint_wait)
    if raw_wait > MAX_WAIT:
        return raw_wait
    if hint_wait > (header_wait or 0.0) or hint_wait != int(hint_wait):
        return min(MAX_WAIT, round(raw_wait + RETRY_CUSHION, 2))
    return raw_wait


def _rate_limit_message(detail: str, provider: str = "Groq") -> str:
    """Show quota details without echoing organization identifiers or raw JSON."""
    message = f"HTTP 429: {provider} rate limit"
    quota = re.search(
        r"\b(?:tokens|requests) per (?:minute|day|hour)\b|\b(?:TPM|RPM|TPD|RPD)\b",
        detail,
        re.IGNORECASE,
    )
    if quota:
        message += f" ({quota.group()})"
    for label in ("Limit", "Used", "Requested"):
        match = re.search(rf"\b{label}[: ]+([\d,]*\d)", detail, re.IGNORECASE)
        if match:
            message += f", {label.lower()} {match[1]}"
    return message


class APIError(Exception):
    pass


class Retryable(Exception):
    def __init__(self, problem, wait=None):
        super().__init__(problem)
        self.wait = wait


@dataclass
class Reply:
    text: str = ""
    reasoning: str = ""
    tool_calls: list = field(default_factory=list)
    finish_reason: str | None = None
    prompt_tokens: int = 0
    completion_tokens: int = 0


class GroqClient:
    name = "Groq"
    extra_body: ClassVar[dict] = {}  # added to every chat request

    def __init__(self, api_key, base_url, note=lambda text: print(text, file=sys.stderr)):
        self.api_key = api_key
        self.base_url = base_url
        self.note = note
        self.tpm_limits: dict[str, int] = {}

    def token_limit(self, model: str) -> int | None:
        """Return the last observed tokens-per-minute limit for model, if known."""
        return self.tpm_limits.get(model)

    def _record_header_limit(self, model: str | None, headers) -> None:
        if not model or not headers:
            return
        raw_limit = headers.get("x-ratelimit-limit-tokens")
        if raw_limit is None:
            return
        try:
            limit = int(str(raw_limit).replace(",", "").strip())
        except ValueError:
            return
        if limit > 0:
            self.tpm_limits[model] = limit

    def models(self):
        found = self._retry(lambda: self._read_json("/models"))
        return sorted(m["id"] for m in found["data"])

    def chat(
        self,
        model,
        messages,
        tools,
        on_text,
        *,
        reasoning_effort=None,
        on_reasoning=None,
    ):
        """Stream one reply, passing text to on_text and reasoning to on_reasoning."""
        body = {"model": model, "messages": messages, "stream": True, **self.extra_body}
        if tools:
            body["tools"] = tools
        if reasoning_effort:
            body["reasoning_effort"] = reasoning_effort
        shown = False

        def show(text):
            nonlocal shown
            shown = True
            on_text(text)

        def attempt():
            try:
                with self._open("/chat/completions", body) as response:
                    self._record_header_limit(model, getattr(response, "headers", None))
                    return read_stream(response, show, on_reasoning)
            except Retryable as e:
                if shown:  # a retry would print the answer twice
                    raise APIError(f"The reply was cut off. {e}") from None
                raise

        return self._retry(attempt)

    def _read_json(self, path):
        with self._open(path) as response:
            return json.load(response)

    def _open(self, path, body=None):
        model = body.get("model") if isinstance(body, dict) else None
        request = urllib.request.Request(
            self.base_url + path,
            data=json.dumps(body).encode() if body else None,
            headers={
                "Authorization": f"Bearer {self.api_key}",
                "Content-Type": "application/json",
                # urllib's default User-Agent can be rejected by the API's firewall.
                "User-Agent": "faraday-harness/0.4",
            },
        )
        try:
            return urllib.request.urlopen(request, timeout=120)
        except urllib.error.HTTPError as e:
            detail = e.read().decode(errors="replace")
            self._record_header_limit(model, e.headers)
            if model and (parsed_limit := _extract_tpm_limit(detail, e.code)):
                self.tpm_limits[model] = parsed_limit
            if e.code == 429:
                message = _rate_limit_message(detail, self.name)
                if _is_oversized_tpm_request(detail):
                    raise APIError(message) from None
                wait = _retry_wait(e.headers, detail)
                if _DAILY_LIMIT.search(detail) and wait is None:
                    raise APIError(message) from None
                raise Retryable(message, wait) from None
            problem = f"HTTP {e.code}: {detail[:500]}"
            # tool_use_failed: the model wrote a malformed tool call; asking again helps.
            if e.code >= 500 or "tool_use_failed" in detail:
                raise Retryable(problem, e.headers.get("retry-after")) from None
            raise APIError(problem) from None

    def _retry(self, attempt):
        for number in range(MAX_RETRIES + 1):
            try:
                return attempt()
            except Retryable as e:
                problem, wait = str(e), e.wait
            except (OSError, http.client.HTTPException) as e:
                problem, wait = f"Network error: {e}", None
            try:
                wait = max(float(wait), 0)
            except (TypeError, ValueError):
                wait = 2**number
            if wait > MAX_WAIT and problem.startswith("HTTP 429:"):
                raise APIError(f"{problem}. Retry after {wait:g}s.")
            if number == MAX_RETRIES or wait > MAX_WAIT:
                raise APIError(problem)
            self.note(f"retrying in {wait:g}s: {problem[:140]}")
            time.sleep(wait)


class OllamaClient(GroqClient):
    """Ollama Cloud, which speaks the same API but reports usage only when asked."""

    name = PROVIDERS["ollama"].name
    extra_body: ClassVar[dict] = {"stream_options": {"include_usage": True}}


def make_client(config, note=lambda text: print(text, file=sys.stderr)):
    kind = OllamaClient if config.provider == "ollama" else GroqClient
    return kind(config.api_key, config.base_url, note)


def read_stream(lines, on_text, on_reasoning=None):
    """Build a Reply from server-sent events.

    Groq documents the [DONE] marker but not the exact shape of streamed tool
    calls, usage, reasoning or errors, so common OpenAI-style variants are accepted.
    """
    reply, calls, done = Reply(), {}, False
    try:
        for line in lines:
            if not line.startswith(b"data:"):
                continue
            data = line[5:].strip()
            if data == b"[DONE]":
                done = True
                break
            chunk = json.loads(data)
            if chunk.get("error"):
                problem = f"Error from the model: {json.dumps(chunk['error'])[:500]}"
                raise Retryable(problem)
            usage = chunk.get("usage") or (chunk.get("x_groq") or {}).get("usage")
            if usage:
                reply.prompt_tokens = usage.get("prompt_tokens", 0)
                reply.completion_tokens = usage.get("completion_tokens", 0)
            for choice in chunk.get("choices") or []:
                reply.finish_reason = choice.get("finish_reason") or reply.finish_reason
                delta = choice.get("delta") or {}
                reasoning_piece = delta.get("reasoning") or delta.get("reasoning_content")
                if reasoning_piece:
                    reply.reasoning += reasoning_piece
                    if on_reasoning:
                        on_reasoning(reasoning_piece)
                if delta.get("content"):
                    reply.text += delta["content"]
                    on_text(delta["content"])
                for position, part in enumerate(delta.get("tool_calls") or []):
                    add_tool_call(calls, part.get("index", position), part)
    except (OSError, http.client.HTTPException, json.JSONDecodeError) as e:
        raise Retryable(f"Connection problem: {e}") from None
    if not done and not reply.finish_reason:
        raise Retryable("The stream ended early.")
    reply.tool_calls = [calls[index] for index in sorted(calls)]
    return reply


def add_tool_call(calls, index, part):
    """Merge a streamed piece of a tool call; arguments may arrive in fragments."""
    call = calls.setdefault(
        index, {"id": "", "type": "function", "function": {"name": "", "arguments": ""}}
    )
    function = part.get("function") or {}
    call["id"] = part.get("id") or call["id"]
    call["function"]["name"] = function.get("name") or call["function"]["name"]
    call["function"]["arguments"] += function.get("arguments") or ""
