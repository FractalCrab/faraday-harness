"""Talks to the Groq API over HTTP, with streaming (including reasoning) and retries."""

import http.client
import json
import sys
import time
import urllib.error
import urllib.request
from dataclasses import dataclass, field

MAX_RETRIES = 4
MAX_WAIT = 60  # seconds; give up rather than wait longer than this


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
    def __init__(self, api_key, base_url, note=lambda text: print(text, file=sys.stderr)):
        self.api_key = api_key
        self.base_url = base_url
        self.note = note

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
        body = {"model": model, "messages": messages, "stream": True}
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
            problem = f"HTTP {e.code}: {detail[:500]}"
            # tool_use_failed: the model wrote a malformed tool call; asking again helps.
            if e.code == 429 or e.code >= 500 or "tool_use_failed" in detail:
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
            if number == MAX_RETRIES or wait > MAX_WAIT:
                raise APIError(problem)
            self.note(f"retrying in {wait:g}s: {problem[:100]}")
            time.sleep(wait)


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
                problem = f"Error from Groq: {json.dumps(chunk['error'])[:500]}"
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
