"""The agent loop: call the model, run its tools, compact context, commit completed steps."""

import json

from faraday_harness import tools
from faraday_harness.core import compaction, context
from faraday_harness.core.approvals import ApprovalPolicy
from faraday_harness.core.client import APIError
from faraday_harness.storage.history import EditHistory

TIGHT_TPM_THRESHOLD = 16_000
TPM_CONTEXT_RATIO = 0.70
MIN_EFFECTIVE_CONTEXT = 1_000
MIN_EFFECTIVE_OUTPUT = 2_000
MAX_FAILED_COMMANDS = 3  # in a row, before run_shell is turned off for the turn
STOPPED_NOTE = "(This request was stopped before I could finish it.)"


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
        self.last_turn_completed_steps = False
        self.failed_commands = 0  # shell commands that failed in a row this turn

    def _model_tpm_limit(self) -> int | None:
        getter = getattr(self.client, "token_limit", None)
        if not callable(getter):
            return None
        limit = getter(self.config.model)
        return limit if isinstance(limit, int) and limit > 0 else None

    def context_budget(self) -> int:
        """Effective context budget, capped by the model's observed TPM limit when smaller."""
        configured = getattr(self.config, "max_context_tokens", 64_000)
        tpm = self._model_tpm_limit()
        if tpm is None:
            return configured
        tpm_budget = max(MIN_EFFECTIVE_CONTEXT, int(tpm * TPM_CONTEXT_RATIO))
        return min(configured, tpm_budget)

    def _effective_max_output(self) -> int:
        configured = getattr(self.config, "max_output", 8_000)
        tpm = self._model_tpm_limit()
        if tpm is None:
            return configured
        return min(configured, max(MIN_EFFECTIVE_OUTPUT, int(tpm * 0.5)))

    def _prefer_local_compaction(self) -> bool:
        tpm = self._model_tpm_limit()
        return tpm is not None and tpm <= TIGHT_TPM_THRESHOLD

    def send(self, text: str) -> None:
        """Answer one user message.

        If an error or Ctrl-C happens before any tool step completes, the entire
        turn is rolled back. Once a tool step has completed (potentially modifying
        files), completed steps are preserved so history stays in sync with disk.
        """
        turn_start = len(self.messages)
        self.history.begin_turn()
        user_message = {"role": "user", "content": text}
        self.messages.append(user_message)
        self.last_turn_completed_steps = False
        try:
            self._loop()
        except BaseException:  # including Ctrl-C
            # Only drop the user turn if no tool step completed; otherwise keep
            # completed steps so conversation history stays aligned with disk edits.
            if not self.last_turn_completed_steps:
                if len(self.messages) == turn_start + 1:
                    del self.messages[turn_start:]
                elif self.messages and self.messages[-1] is user_message:
                    self.messages.pop()
            else:
                # Close the turn, or the model would answer it along with the next message.
                self.messages.append({"role": "assistant", "content": STOPPED_NOTE})
            raise

    def compact(self, focus: str = "") -> str:
        """Compact older conversation history to free context window."""
        self.ui.busy("Compacting")
        try:
            budget = self.context_budget()
            max_transcript_chars = min(
                compaction.DEFAULT_MAX_TRANSCRIPT_CHARS,
                max(2_000, int(budget * compaction.CHARS_PER_TOKEN * 0.55)),
            )
            compacted, note = compaction.compact_messages(
                self.client,
                self.config.model,
                self.messages,
                focus=focus,
                max_transcript_chars=max_transcript_chars,
            )
        finally:
            self.ui.stop()
        self.messages[:] = compacted
        self.last_prompt_tokens = 0
        return note

    def _maybe_auto_compact(
        self, system_text: str, tool_schemas: list[dict] = (), *, force: bool = False
    ) -> bool:
        if not force and not getattr(self.config, "auto_compact", True):
            return False
        self.ui.busy("Compacting context")
        try:
            updated, note = compaction.auto_compact(
                self.client,
                self.config.model,
                self.messages,
                system_text=system_text,
                tools=list(tool_schemas) if tool_schemas else None,
                max_context_tokens=self.context_budget(),
                last_prompt_tokens=self.last_prompt_tokens,
                force=force,
                prefer_local=self._prefer_local_compaction(),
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
                    and self._maybe_auto_compact(system["content"], tool_schemas, force=True)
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
                provider=self.config.provider,
                read_only=self.config.read_only,
            ),
        }
        tool_schemas = tools.schemas(read_only=self.config.read_only)
        on_reasoning = getattr(self.ui, "reasoning", None)
        failed_calls: dict[tuple[str, str], int] = {}
        self.failed_commands = 0

        for _ in range(self.config.max_steps):
            self._maybe_auto_compact(system["content"], tool_schemas)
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
            self.last_turn_completed_steps = True

        self.ui.note(f"stopped after {self.config.max_steps} steps; say 'continue' to go on")

    def _run(self, function: dict, failed_calls: dict[tuple[str, str], int]) -> str:
        name, arguments = function["name"], function["arguments"]
        if name == "run_shell" and self.failed_commands >= MAX_FAILED_COMMANDS:
            self.ui.tool(name, tools.brief(arguments))
            self.ui.stop()
            output = (
                f"Error: run_shell is off for this turn after {self.failed_commands} failed "
                "commands in a row. Tell the user what you tried and why it failed."
            )
            self.ui.result(output)
            return output
        try:
            output = tools.run(
                self.config,
                name,
                arguments,
                self.ui.approve,
                self.ui.tool,
                policy=self.policy,
                history=self.history,
                max_output=self._effective_max_output(),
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
        output += self._count_failed_commands(name, output)
        self.ui.result(output)
        return output

    def _count_failed_commands(self, name: str, output: str) -> str:
        """Track failed shell commands in a row, and return any note to add for the model."""
        chosen = tools.TOOLS.get(name)
        if output.startswith("The user declined") or not chosen:
            return ""
        if name != "run_shell":
            if chosen.category == "edit" and not output.startswith("Error:"):
                self.failed_commands = 0  # something changed, so trying again makes sense
            return ""
        if not _command_failed(output):
            self.failed_commands = 0
            return ""
        self.failed_commands += 1
        if self.failed_commands >= MAX_FAILED_COMMANDS:
            return (
                f"\n[Note: {self.failed_commands} commands in a row have failed, so run_shell is "
                "off for this turn. Tell the user what you tried and why it failed.]"
            )
        if self.failed_commands > 1:
            return (
                f"\n[Note: {self.failed_commands} commands in a row have failed. Do not guess "
                "another variation. Work out the cause first, or tell the user what is wrong.]"
            )
        return ""


def _command_failed(output: str) -> bool:
    return output.startswith(("Error:", "Stopped after")) or (
        output.startswith("exit code ") and not output.startswith("exit code 0\n")
    )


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
