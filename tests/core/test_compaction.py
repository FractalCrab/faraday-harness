"""Tests for context compaction: pruning, multi/mid-turn summarization, auto-compact, and overflow recovery."""

import pytest

from faraday_harness.config import Config
from faraday_harness.core import compaction
from faraday_harness.core.agent import STOPPED_NOTE, Agent
from faraday_harness.core.client import APIError, Reply
from faraday_harness.interface.plain import PlainUI


class _FakeClient:
    def __init__(self, responses):
        self.responses = list(responses)
        self.calls = []

    def chat(self, model, messages, tools, on_text, **kwargs):
        self.calls.append({"model": model, "messages": messages, "tools": tools})
        item = self.responses.pop(0)
        if isinstance(item, BaseException):
            raise item
        if item.text:
            on_text(item.text)
        return item


def _tool_step(idx: int, output: str) -> list[dict]:
    return [
        {
            "role": "assistant",
            "content": "",
            "tool_calls": [
                {"id": f"c{idx}", "type": "function", "function": {"name": "read_file", "arguments": "{}"}}
            ],
        },
        {"role": "tool", "tool_call_id": f"c{idx}", "content": output},
    ]


def test_token_estimation_and_overflow_detection():
    msgs = [{"role": "user", "content": "a" * 400}]
    assert compaction.estimate_tokens(msgs) >= 100
    assert compaction.is_context_overflow(APIError("HTTP 413: Request too large"))
    assert compaction.is_context_overflow(APIError("HTTP 400: maximum context length exceeded"))
    assert not compaction.is_context_overflow(APIError("HTTP 401: invalid api key"))


def test_compact_messages_with_focus():
    client = _FakeClient([Reply(text="Summary focusing on auth module.")])
    messages = [
        {"role": "user", "content": "read auth.py"},
        *_tool_step(1, "line 1\n" + "x" * 1000),
        {"role": "assistant", "content": "done reading"},
        {"role": "user", "content": "edit auth.py"},
        {"role": "assistant", "content": "edited"},
        {"role": "user", "content": "next step"},
        {"role": "assistant", "content": "ready"},
    ]
    compacted, note = compaction.compact_messages(
        client, "m", messages, keep_recent=2, focus="preserve auth decisions"
    )
    assert "Compacted 8 messages" in note
    assert "preserve auth decisions" in client.calls[0]["messages"][0]["content"]
    assert client.calls[0]["tools"] == []
    assert "Summary focusing on auth module." in compacted[0]["content"]
    assert compacted[-2:] == messages[-2:]


def test_mid_turn_compaction_keeps_tool_pairs_valid():
    client = _FakeClient([Reply(text="Completed reading files 1-3.")])
    # Single user turn followed by 4 tool steps (no second user message)
    messages = [
        {"role": "user", "content": "audit the whole repo"},
        *_tool_step(1, "file 1 " + "a" * 400),
        *_tool_step(2, "file 2 " + "b" * 400),
        *_tool_step(3, "file 3 " + "c" * 400),
        *_tool_step(4, "file 4 " + "d" * 400),
    ]
    compacted, note = compaction.compact_messages(client, "m", messages, keep_recent=2)
    assert "Compacted 9 messages down to 3" in note
    # Summary (user) -> assistant(tool_calls c4) -> tool(c4): valid role sequence!
    assert [m["role"] for m in compacted] == ["user", "assistant", "tool"]
    assert compacted[2]["tool_call_id"] == "c4"


def test_auto_compact_tier1_prune_without_llm_call():
    client = _FakeClient([])  # must NOT be called for tier-1 pruning
    messages = [
        {"role": "user", "content": "step 1"},
        *_tool_step(1, "big output\n" + "x" * 4000),
        {"role": "assistant", "content": "done"},
        {"role": "user", "content": "step 2"},
        {"role": "assistant", "content": "ok"},
    ]
    # Budget 1400 tokens: estimated ~1050 (>65% prune threshold), after pruning ~120 (<80%)
    updated, note = compaction.auto_compact(client, "m", messages, max_context_tokens=1400)
    assert note is not None and "auto-pruned" in note
    assert client.calls == []
    assert updated[2]["content"].startswith("[pruned earlier tool output")


def test_auto_compact_tier2_and_emergency_fallback():
    messages = [
        {"role": "user", "content": "u1 " + "a" * 800},
        {"role": "assistant", "content": "a1 " + "b" * 800},
        {"role": "user", "content": "u2 " + "c" * 800},
        {"role": "assistant", "content": "a2 " + "d" * 800},
        {"role": "user", "content": "u3"},
        {"role": "assistant", "content": "a3"},
        {"role": "user", "content": "u4"},
        {"role": "assistant", "content": "a4"},
    ]
    # Tier 2 succeeds via model summary
    ok_client = _FakeClient([Reply(text="Concise summary")])
    compacted, note = compaction.auto_compact(ok_client, "m", messages, max_context_tokens=500)
    assert note is not None and "auto-compacted" in note
    assert len(compacted) == 6
    assert compaction.estimate_tokens(compacted) < compaction.estimate_tokens(messages)

    # Tier 3 fallback trims locally when summary API call fails
    fail_client = _FakeClient([APIError("HTTP 413: Request too large")])
    trimmed, note2 = compaction.auto_compact(fail_client, "m", messages, max_context_tokens=500)
    assert note2 is not None and "auto-trimmed" in note2
    assert len(trimmed) == 4


def test_agent_recovers_from_context_overflow(tmp_path):
    history = [
        {"role": "user", "content": "earlier task " + "x" * 600},
        {"role": "assistant", "content": "earlier answer " + "y" * 600},
        {"role": "user", "content": "second task"},
        {"role": "assistant", "content": "second answer"},
    ]
    # First chat call fails with 413 -> agent summarizes -> retries -> succeeds!
    client = _FakeClient(
        [
            APIError("HTTP 413: Request too large"),
            Reply(text="Summary of earlier tasks."),
            Reply(text="Recovered answer."),
        ]
    )
    config = Config(api_key="k", root=tmp_path, max_context_tokens=100_000, auto_compact=True)
    agent = Agent(config, client, PlainUI(), history)
    agent.send("continue")

    assert agent.messages[-1]["content"] == "Recovered answer."
    assert "[Earlier conversation summary]" in agent.messages[0]["content"]
    assert len(client.calls) == 3


def test_rate_limits_do_not_trigger_context_recovery(tmp_path):
    for error in (
        "HTTP 429: Rate limit reached on tokens per minute. Limit 8000 tokens",
        "HTTP 429: too many tokens",
        "Error from Groq: rate_limit_exceeded on tokens per minute",
    ):
        history = [{"role": "user", "content": "first"}, {"role": "assistant", "content": "ok"}] * 5
        client = _FakeClient([APIError(error)])
        agent = Agent(Config(api_key="k", root=tmp_path), client, PlainUI(), history)
        with pytest.raises(APIError) as caught:
            agent.send("continue")
        assert str(caught.value) == error
        assert len(client.calls) == 1
        assert agent.messages == history


def test_rate_limited_summary_preserves_history():
    messages = [{"role": "user", "content": "task"}, {"role": "assistant", "content": "ok"}] * 5
    client = _FakeClient([APIError("HTTP 429: tokens per minute")])
    with pytest.raises(APIError, match="429"):
        compaction.auto_compact(client, "m", messages, force=True)


def test_auto_compaction_rejects_unhelpful_summary():
    messages = [{"role": "user", "content": "task"}, {"role": "assistant", "content": "ok"}] * 5
    client = _FakeClient([Reply(text="long summary " * 100)])
    assert compaction.auto_compact(client, "m", messages, force=True) == (messages, None)


def test_oversized_tpm_429_triggers_overflow_detection():
    assert compaction.is_context_overflow(
        APIError("HTTP 429: Groq rate limit (tokens per minute), limit 6000, used 0, requested 6850")
    )
    assert not compaction.is_context_overflow(
        APIError("HTTP 429: Groq rate limit (tokens per minute), limit 8000, used 7000, requested 4600")
    )
    assert not compaction.is_context_overflow(
        APIError("HTTP 429: Groq rate limit (tokens per day), limit 6000, used 5000, requested 7000")
    )


def test_tight_tpm_model_compacts_locally_without_burning_summary_tokens(tmp_path):
    class _TightTPMClient(_FakeClient):
        def __init__(self, responses, limit):
            super().__init__(responses)
            self._limit = limit

        def token_limit(self, model):
            return self._limit

    # Build a 34-message history similar to a long session on openai/gpt-oss-20b (8k TPM).
    history = []
    for i in range(17):
        history.append({"role": "user", "content": f"question {i} " + "x" * 160})
        history.append({"role": "assistant", "content": f"answer {i} " + "y" * 160})

    # First call fails with 413 (8000 TPM) -> agent trims locally (NO summary API call!) -> retries -> succeeds.
    client = _TightTPMClient(
        [
            APIError("HTTP 413: Request too large (TPM): Limit 8000, Requested 9200"),
            Reply(text="Cloudy, 12C in London."),
        ],
        limit=8_000,
    )
    config = Config(api_key="k", root=tmp_path, model="openai/gpt-oss-20b", max_context_tokens=64_000)
    agent = Agent(config, client, PlainUI(), history)
    agent.send("weather in london")

    # Only 2 API calls: the failed 413 and the successful retry (no 3rd LLM summarization call!).
    assert len(client.calls) == 2
    assert agent.messages[-1]["content"] == "Cloudy, 12C in London."
    assert len(agent.messages) < len(history)
    assert agent.context_budget() == 5_600


def test_force_overflow_recovery_prunes_tool_outputs_without_llm_call(tmp_path):
    history = [
        {"role": "user", "content": "check python docs"},
        *_tool_step(1, "Source: https://docs.python.org/\n" + "z" * 6000),
        *_tool_step(2, "Source: https://docs.python.org/lazy\n" + "w" * 6000),
    ]
    client = _FakeClient(
        [
            APIError("HTTP 413: Request too large"),
            Reply(text="It is 11C and overcast in London."),
        ]
    )
    config = Config(api_key="k", root=tmp_path, max_context_tokens=64_000)
    agent = Agent(config, client, PlainUI(), history)
    agent.send("weather in london")

    # Pruning the two 6000-char earlier tool results recovered with zero summarization calls.
    assert len(client.calls) == 2
    assert agent.messages[-1]["content"] == "It is 11C and overcast in London."
    assert "[pruned earlier tool output" in agent.messages[2]["content"]
    assert "[pruned earlier tool output" in agent.messages[4]["content"]


def test_rollback_drops_failed_user_turn_even_after_compaction(tmp_path):
    history = [
        {"role": "user", "content": f"earlier {i} " + "a" * 300}
        if i % 2 == 0
        else {"role": "assistant", "content": f"reply {i} " + "b" * 300}
        for i in range(10)
    ]
    # First call hits 413 -> compacts -> retry fails with transient 429 -> failed user prompt is popped!
    client = _FakeClient(
        [
            APIError("HTTP 413: Request too large"),
            Reply(text="Short summary."),
            APIError("HTTP 429: Groq rate limit (tokens per minute), limit 8000, used 7500, requested 2000"),
        ]
    )
    agent = Agent(Config(api_key="k", root=tmp_path), client, PlainUI(), history)
    with pytest.raises(APIError, match="429"):
        agent.send("weather in london")
    assert all(m.get("content") != "weather in london" for m in agent.messages)
    assert "[Earlier conversation summary]" in agent.messages[0]["content"]


@pytest.mark.parametrize("problem", [APIError("HTTP 500: down"), KeyboardInterrupt()])
def test_stopped_turn_is_closed_after_a_completed_tool_step(tmp_path, problem):
    step = {"id": "c1", "type": "function", "function": {"name": "list_files", "arguments": "{}"}}
    client = _FakeClient([Reply(tool_calls=[step]), problem, Reply(text="Cloudy.")])
    agent = Agent(Config(api_key="k", root=tmp_path), client, PlainUI())
    with pytest.raises(type(problem)):
        agent.send("play a song")
    assert [m["role"] for m in agent.messages] == ["user", "assistant", "tool", "assistant"]
    assert agent.messages[-1]["content"] == STOPPED_NOTE

    agent.send("weather")
    assert [m["content"] for m in agent.messages[-2:]] == ["weather", "Cloudy."]


def test_estimate_tokens_counts_tool_schemas():
    msgs = [{"role": "user", "content": "hi"}]
    sample_tools = [{"type": "function", "function": {"name": "foo", "description": "x" * 400}}]
    without_tools = compaction.estimate_tokens(msgs)
    with_tools = compaction.estimate_tokens(msgs, tools=sample_tools)
    assert with_tools >= without_tools + 100


def test_cli_ask_saves_session_after_compaction_shrinks_history(tmp_path):
    from faraday_harness import cli
    from faraday_harness.storage import sessions

    history = [
        {"role": "user", "content": f"earlier {i} " + "a" * 300}
        if i % 2 == 0
        else {"role": "assistant", "content": f"reply {i} " + "b" * 300}
        for i in range(12)
    ]
    client = _FakeClient(
        [
            APIError("HTTP 413: Request too large"),
            Reply(text="Compact summary."),
            Reply(text="Done."),
        ]
    )
    session_path = tmp_path / "session.json"
    agent = Agent(Config(api_key="k", root=tmp_path), client, PlainUI(), history)
    assert cli.ask(agent, session_path, "weather in london") is True
    assert session_path.exists()
    saved = sessions.load(session_path)
    assert saved[-1]["content"] == "Done."
    assert len(saved) < len(history)
