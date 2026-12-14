"""The agent loop: call the model, run its tools, compact context, commit completed steps."""

import json

from faraday_harness import tools
from faraday_harness.core import compaction, context
from faraday_harness.core.approvals import ApprovalPolicy
from faraday_harness.core.client import APIError
from faraday_harness.storage.history import EditHistory


class Agent:
    def __init__(self, config, client, ui, messages=(), *, policy=None, history=None):
        self.config = config
        self.client = client
        self.ui = ui  # see interface/plain.py and interface/terminal.py
        self.messages = list(messages)
        self.policy = policy or ApprovalPolicy.from_config(config)
        self.history = history or EditHistory()
        self.prompt_tokens = 0
        self.completion_tokens = 0
        self.last_prompt_tokens = 0

    def send(self, text: str) -> None:
        """Answer one user message.

        If an error or Ctrl-C happens before any tool step completes, the entire
        turn is rolled back. Once a tool step has completed (potentially modifying
        files), completed steps are preserved so history stays in sync with disk.
        """
        turn_start = len(self.messages)
        self.history.begin_turn()
        self.messages.append({"role": "user", "content": text})
        try:
            self._loop()
        except BaseException:  # including Ctrl-C
            # Only drop the user turn if no tool step completed; otherwise keep
            # completed steps so conversation history stays aligned with disk edits.
            if len(self.messages) == turn_start + 1:
                del self.messages[turn_start:]
            raise

    def compact(self, focus: str = "") -> str:
        """Compact older conversation history to free context window."""
        self.ui.busy("Compacting")
        try:
            compacted, note = compaction.compact_messages(
                self.client, self.config.model, self.messages, focus=focus
            )
        finally:
            self.ui.stop()
        self.messages[:] = compacted
        self.last_prompt_tokens = 0
        return note

    def _maybe_auto_compact(self, system_text: str, *, force: bool = False) -> bool:
        if not force and not getattr(self.config, "auto_compact", True):
            return False
        self.ui.busy("Compacting context")
        try:
            updated, note = compaction.auto_compact(
                self.client,
                self.config.model,
                self.messages,
                system_text=system_text,
                max_context_tokens=getattr(self.config, "max_context_tokens", 64_000),
                last_prompt_tokens=self.last_prompt_tokens,
                force=force,
            )
        finally:
            self.ui.stop()
        if note is None:
            return False
        self.messages[:] = updated
        self.last_prompt_tokens = 0
        self.ui.note(note)
        return True

    def _call_model(self, system: dict, tool_schemas: list[dict], on_reasoning):
        """Call the model, automatically recovering once if context length overflows."""
        for attempt in range(2):
            self.ui.busy("Thinking")
            try:
                return self.client.chat(
                    self.config.model,
                    [system, *self.messages],
                    tool_schemas,
                    self.ui.write,
                    reasoning_effort=self.config.reasoning_effort,
                    on_reasoning=on_reasoning,
                )
            except APIError as e:
                if (
                    attempt == 0
                    and getattr(self.config, "auto_compact", True)
                    and compaction.is_context_overflow(e)
                    and self._maybe_auto_compact(system["content"], force=True)
                ):
                    self.ui.note("context limit hit; compacted and retrying")
                    continue
                raise
            finally:
                self.ui.stop()
        raise AssertionError("unreachable")

    def _loop(self) -> None:
        system = {
            "role": "system",
            "content": context.build_system_prompt(
                self.config.root,
                model=self.config.model,
                read_only=self.config.read_only,
            ),
        }
        tool_schemas = tools.schemas(read_only=self.config.read_only)
        on_reasoning = getattr(self.ui, "reasoning", None)
        failed_calls: dict[tuple[str, str], int] = {}

        for _ in range(self.config.max_steps):
            self._maybe_auto_compact(system["content"])
            reply = self._call_model(system, tool_schemas, on_reasoning)

            if reply.prompt_tokens:
                self.last_prompt_tokens = reply.prompt_tokens
            self.prompt_tokens += reply.prompt_tokens
            self.completion_tokens += reply.completion_tokens
            if reply.finish_reason == "length":
                self.ui.note("the reply hit the model's length limit")

            message = {"role": "assistant", "content": reply.text}
            if not reply.tool_calls:
                self.messages.append(message)
                return

            outputs = [self._run(call["function"], failed_calls) for call in reply.tool_calls]
            message["tool_calls"] = [valid(call) for call in reply.tool_calls]
            self.messages.append(message)
            for call, output in zip(reply.tool_calls, outputs):
                self.messages.append(
                    {"role": "tool", "tool_call_id": call["id"], "content": output}
                )

        self.ui.note(f"stopped after {self.config.max_steps} steps; say 'continue' to go on")

    def _run(self, function: dict, failed_calls: dict[tuple[str, str], int]) -> str:
        name, arguments = function["name"], function["arguments"]
        try:
            output = tools.run(
                self.config,
                name,
                arguments,
                self.ui.approve,
                self.ui.tool,
                policy=self.policy,
                history=self.history,
            )
        finally:
            self.ui.stop()
        if output.startswith("Error:"):
            key = (name, _canonical_args(arguments))
            failed_calls[key] = failed_calls.get(key, 0) + 1
            if failed_calls[key] >= 2:
                output += (
                    "\n[Note: This exact call already failed. Fix the parameter names/values "
                    "or answer the user directly instead of repeating it.]"
                )
        self.ui.result(output)
        return output


def _canonical_args(raw_args: str) -> str:
    try:
        return json.dumps(json.loads(raw_args or "{}"), sort_keys=True)
    except ValueError:
        return raw_args


def valid(call: dict) -> dict:
    """Replace malformed arguments, which the API could reject when sent back."""
    try:
        if isinstance(json.loads(call["function"]["arguments"]), dict):
            return call
    except ValueError:
        pass
    return {**call, "function": {**call["function"], "arguments": "{}"}}
