import io
import urllib.error
from unittest.mock import Mock

import pytest

from faraday_harness.core import client


@pytest.mark.parametrize("wait", [27, 90])
def test_quota_message_and_retry_delay(monkeypatch, wait):
    body = (
        b'{"error":{"message":"Rate limit reached in organization org_private '
        b'on tokens per minute (TPM): Limit 8000, Used 7000, Requested 4600"}}'
    )
    error = urllib.error.HTTPError(
        "https://example.com", 429, "Too many requests", {"retry-after": str(wait)}, io.BytesIO(body)
    )
    request = Mock(side_effect=[error, "success"])
    sleep = Mock()
    monkeypatch.setattr(client.urllib.request, "urlopen", request)
    monkeypatch.setattr(client.time, "sleep", sleep)
    notes = []
    api = client.GroqClient("fake", "https://example.com", notes.append)

    def attempt():
        return api._open("/models")

    if wait == 27:
        assert api._retry(attempt) == "success"
        sleep.assert_called_once_with(27)
        message = notes[0]
    else:
        with pytest.raises(client.APIError) as caught:
            api._retry(attempt)
        sleep.assert_not_called()
        message = str(caught.value)
    assert f"{wait}s" in message and "org_private" not in message
    assert "tokens per minute" in message and "requested 4600" in message


def test_fractional_try_again_hint_adds_cushion_over_truncated_retry_after(monkeypatch):
    body = (
        b'{"error":{"message":"Rate limit reached for model `openai/gpt-oss-20b` in organization '
        b'`org_private` on tokens per minute (TPM): Limit 8000, Used 5200, Requested 4600. '
        b'Please try again in 16.45s."}}'
    )
    error = urllib.error.HTTPError(
        "https://example.com", 429, "Too many requests", {"retry-after": "16"}, io.BytesIO(body)
    )
    request = Mock(side_effect=[error, "success"])
    sleep = Mock()
    monkeypatch.setattr(client.urllib.request, "urlopen", request)
    monkeypatch.setattr(client.time, "sleep", sleep)
    api = client.GroqClient("fake", "https://example.com", lambda _note: None)

    assert api._retry(lambda: api._open("/chat/completions", {"model": "openai/gpt-oss-20b"})) == "success"
    sleep.assert_called_once_with(16.75)
    assert api.token_limit("openai/gpt-oss-20b") == 8000


def test_oversized_single_request_429_fails_fast_without_retrying(monkeypatch):
    body = (
        b'{"error":{"message":"Rate limit reached for model `llama-3.1-8b-instant` in organization '
        b'`org_private` on tokens per minute (TPM): Limit 6000, Used 0, Requested 6850. '
        b'Please try again in 8.5s."}}'
    )
    error = urllib.error.HTTPError(
        "https://example.com", 429, "Too many requests", {"retry-after": "8"}, io.BytesIO(body)
    )
    request = Mock(side_effect=[error])
    sleep = Mock()
    monkeypatch.setattr(client.urllib.request, "urlopen", request)
    monkeypatch.setattr(client.time, "sleep", sleep)
    api = client.GroqClient("fake", "https://example.com", lambda _note: None)

    with pytest.raises(client.APIError, match="limit 6000.*requested 6850"):
        api._retry(lambda: api._open("/chat/completions", {"model": "llama-3.1-8b-instant"}))
    sleep.assert_not_called()
    assert api.token_limit("llama-3.1-8b-instant") == 6000


def test_daily_quota_without_retry_after_fails_fast_and_does_not_overwrite_tpm(monkeypatch):
    body = (
        b'{"error":{"message":"Rate limit reached for model `openai/gpt-oss-20b` on '
        b'tokens per day (TPD): Limit 200000, Used 199500, Requested 1200."}}'
    )
    error = urllib.error.HTTPError(
        "https://example.com", 429, "Too many requests", {}, io.BytesIO(body)
    )
    request = Mock(side_effect=[error])
    sleep = Mock()
    monkeypatch.setattr(client.urllib.request, "urlopen", request)
    monkeypatch.setattr(client.time, "sleep", sleep)
    api = client.GroqClient("fake", "https://example.com", lambda _note: None)
    api.tpm_limits["openai/gpt-oss-20b"] = 8000

    with pytest.raises(client.APIError, match="tokens per day"):
        api._retry(lambda: api._open("/chat/completions", {"model": "openai/gpt-oss-20b"}))
    sleep.assert_not_called()
    assert api.token_limit("openai/gpt-oss-20b") == 8000


def test_records_tpm_limit_from_response_header_and_413(monkeypatch):
    class _FakeResponse:
        def __init__(self, headers, lines):
            self.headers = headers
            self._lines = lines

        def __enter__(self):
            return self

        def __exit__(self, *args):
            return False

        def __iter__(self):
            return iter(self._lines)

    stream = _FakeResponse(
        {"x-ratelimit-limit-tokens": "8000"},
        [
            b'data: {"choices":[{"delta":{"content":"hi"}}]}\n',
            b'data: {"choices":[{"delta":{},"finish_reason":"stop"}]}\n',
            b"data: [DONE]\n",
        ],
    )
    monkeypatch.setattr(client.urllib.request, "urlopen", Mock(return_value=stream))
    api = client.GroqClient("fake", "https://example.com", lambda _note: None)
    reply = api.chat("openai/gpt-oss-20b", [{"role": "user", "content": "hi"}], [], lambda _: None)
    assert reply.text == "hi"
    assert api.token_limit("openai/gpt-oss-20b") == 8000

    body_413 = b'{"error":{"message":"Request too large for model `qwen/qwen3-32b` on tokens per minute (TPM): Limit 6000, Requested 7100"}}'
    err_413 = urllib.error.HTTPError("https://example.com", 413, "Too Large", {}, io.BytesIO(body_413))
    monkeypatch.setattr(client.urllib.request, "urlopen", Mock(side_effect=[err_413]))
    with pytest.raises(client.APIError, match="HTTP 413"):
        api._open("/chat/completions", {"model": "qwen/qwen3-32b"})
    assert api.token_limit("qwen/qwen3-32b") == 6000
