"""Tests for running on Ollama Cloud instead of Groq. No key and no network are used."""

import io
import json
import urllib.error

import pytest

from faraday_harness.config import Config
from faraday_harness.core import client as client_module
from faraday_harness.core import context
from faraday_harness.core.client import APIError, make_client
from faraday_harness.storage import preferences


@pytest.fixture
def ollama(monkeypatch, tmp_path):
    for name in ("GROQ_MODEL", "GROQ_BASE_URL"):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path))
    monkeypatch.setenv("GROQ_MY_API_KEY", "groq-key")
    monkeypatch.setenv("OLLAMA_API_KEY", "ollama-key")
    monkeypatch.setenv("FARADAY_PROVIDER", "ollama")


@pytest.fixture
def sent(monkeypatch):
    """Record requests, and answer each with the next item in sent.replies."""

    class Sent(list):
        replies = ()

    record = Sent()

    def urlopen(request, timeout):
        record.append(request)
        reply = record.replies[len(record) - 1]
        if isinstance(reply, Exception):
            raise reply
        return io.BytesIO(reply)

    monkeypatch.setattr(client_module.urllib.request, "urlopen", urlopen)
    monkeypatch.setattr(client_module.time, "sleep", lambda seconds: None)
    return record


def stream(*chunks):
    return b"".join(b"data: " + json.dumps(c).encode() + b"\n\n" for c in chunks) + b"data: [DONE]\n"


def test_settings(ollama):
    config = Config.from_env()
    assert (config.provider, config.api_key) == ("ollama", "ollama-key")
    assert config.base_url == "https://ollama.com/v1"
    assert config.model == "gpt-oss:120b"


def test_groq_settings_do_not_redirect_the_ollama_key(ollama, monkeypatch):
    monkeypatch.setenv("GROQ_BASE_URL", "https://proxy.example")
    assert Config.from_env().base_url == "https://ollama.com/v1"


def test_flag_overrides_environment(ollama):
    config = Config.from_env(provider="groq")
    assert (config.provider, config.api_key) == ("groq", "groq-key")
    assert config.base_url == "https://api.groq.com/openai/v1"
    assert config.model == "openai/gpt-oss-120b"


def test_missing_key_is_named(ollama, monkeypatch):
    monkeypatch.delenv("OLLAMA_API_KEY")
    with pytest.raises(ValueError, match="OLLAMA_API_KEY is not set"):
        Config.from_env()


def test_unknown_provider(ollama, monkeypatch):
    monkeypatch.setenv("FARADAY_PROVIDER", "other")
    with pytest.raises(ValueError, match="groq or ollama"):
        Config.from_env()


def test_each_provider_keeps_its_own_saved_model(ollama, monkeypatch):
    preferences.save_model("groq-model")
    preferences.save_model("cloud-model", "ollama")
    assert Config.from_env().model == "cloud-model"
    assert Config.from_env(provider="groq").model == "groq-model"
    preferences.save_model(None, "ollama")
    monkeypatch.setenv("OLLAMA_MODEL", "from-env")
    assert Config.from_env().model == "from-env"


def test_tool_call_and_usage(ollama, sent):
    call = {"index": 0, "id": "call_1", "function": {"name": "list_files", "arguments": "{}"}}
    sent.replies = [stream(
        {"choices": [{"delta": {"reasoning": "hmm", "tool_calls": [call]}}]},
        {"choices": [{"delta": {}, "finish_reason": "tool_calls"}]},
        {"choices": [], "usage": {"prompt_tokens": 7, "completion_tokens": 3}},
    )]  # fmt: skip
    reply = make_client(Config.from_env()).chat("m", [], [{"x": 1}], print)
    assert reply.tool_calls[0]["function"]["name"] == "list_files"
    assert (reply.prompt_tokens, reply.completion_tokens) == (7, 3)
    assert sent[0].full_url == "https://ollama.com/v1/chat/completions"
    assert sent[0].get_header("Authorization") == "Bearer ollama-key"
    assert json.loads(sent[0].data)["stream_options"] == {"include_usage": True}


def test_rate_limit_names_ollama(ollama, sent):
    limit = urllib.error.HTTPError("u", 429, "x", {"retry-after": "999"}, io.BytesIO(b"{}"))
    sent.replies = [limit]
    with pytest.raises(APIError, match="Ollama Cloud rate limit"):
        make_client(Config.from_env()).chat("m", [], [], print)


def test_groq_requests_are_unchanged(ollama, sent):
    sent.replies = [stream({"choices": [{"delta": {"content": "hi"}, "finish_reason": "stop"}]})]
    make_client(Config.from_env(provider="groq")).chat("m", [], [], lambda text: None)
    assert json.loads(sent[0].data) == {"model": "m", "messages": [], "stream": True}
    assert sent[0].get_header("Authorization") == "Bearer groq-key"


def test_prompt_names_the_provider(tmp_path):
    prompt = context.build_system_prompt(tmp_path, model="m", provider="ollama")
    assert "running on m through Ollama Cloud" in prompt
    assert "running on m through Groq" in context.build_system_prompt(tmp_path, model="m")
