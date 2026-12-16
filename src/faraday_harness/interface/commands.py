"""Interactive slash command handlers for the chat loop."""

from dataclasses import dataclass, field
from pathlib import Path

from faraday_harness.config import REASONING_LEVELS
from faraday_harness.core import context
from faraday_harness.core.client import APIError
from faraday_harness.storage import preferences, sessions
from faraday_harness.tools.paths import shown

COMMANDS = {
    "/model": "show model, save /model <id> across sessions, or /model reset",
    "/models": "list the models you can use",
    "/usage": "show tokens used and current context size",
    "/compact": "summarize older turns to free context space (/compact [focus])",
    "/diff": "show git status and uncommitted diff",
    "/undo": "revert file edits from the last turn",
    "/plan": "toggle read-only plan mode (disables edits and shell)",
    "/reasoning": "show or set reasoning effort (low, medium, high, off)",
    "/sessions": "list recent chats in this folder, or switch with /sessions <n>",
    "/clear": "start a new chat",
    "/logo": "play the logo animation until Ctrl-C",
    "/help": "show this list",
    "/exit": "quit (or Ctrl-D)",
}


@dataclass
class CommandState:
    session: Path
    models: list[str] = field(default_factory=list)


def list_models(client, ui) -> list[str]:
    try:
        models = client.models()
    except APIError as e:
        ui.error(str(e))
        return []
    ui.info("\n".join(models))
    return models


def usage_text(agent) -> str:
    base = f"{agent.prompt_tokens:,} tokens in, {agent.completion_tokens:,} out"
    if agent.last_prompt_tokens:
        budget_fn = getattr(agent, "context_budget", None)
        budget = budget_fn() if callable(budget_fn) else getattr(agent.config, "max_context_tokens", 0)
        if budget > 0:
            pct = min(100, round(agent.last_prompt_tokens * 100 / budget))
            return f"{base} (ctx {agent.last_prompt_tokens:,}/{budget:,}, {pct}%)"
        return f"{base} (ctx {agent.last_prompt_tokens:,})"
    return base


def completions(state: CommandState) -> dict[str, str]:
    words = dict(COMMANDS)
    for model_id in state.models:
        words[f"/model {model_id}"] = ""
    for level in (*REASONING_LEVELS, "off"):
        words[f"/reasoning {level}"] = ""
    return words


def handle(text: str, agent, state: CommandState) -> bool | None:
    """Dispatch a slash command.

    Returns:
      False -> exit chat
      True  -> command handled
      None  -> not a slash command; send text to the model
    """
    command, _, raw_arg = text.partition(" ")
    arg = raw_arg.strip()
    ui = agent.ui

    if command == "/exit":
        return False
    if command == "/help":
        ui.info("\n".join(f"{name:<11} {meaning}" for name, meaning in COMMANDS.items()))
        return True
    if command == "/logo":
        try:
            ui.welcome(agent.config.model, agent.config.root, loop=True)
        except KeyboardInterrupt:
            pass  # a second Ctrl-C while the animation is closing
        return True
    if command == "/clear":
        agent.messages.clear()
        agent.last_prompt_tokens = 0
        state.session = sessions.new_path()
        ui.info("Started a new chat.")
        return True
    if command == "/model":
        if not arg:
            ui.info(agent.config.model)
            return True
        selected = None if arg == "reset" else arg
        agent.config.model = selected or agent.config.default_model(agent.config.provider)
        try:
            preferences.save_model(selected, agent.config.provider)
        except OSError as error:
            ui.error(f"Using {agent.config.model} for this session only. Could not save model: {error}")
        else:
            ui.info(f"Default model: {agent.config.model}")
        return True
    if command == "/models":
        state.models = list_models(agent.client, ui) or state.models
        return True
    if command == "/usage":
        ui.info(usage_text(agent))
        return True
    if command == "/compact":
        try:
            note = agent.compact(focus=arg)
        except APIError as e:
            ui.error(str(e))
            return True
        try:
            sessions.save(state.session, agent.config.root, agent.messages)
        except OSError as e:
            ui.error(f"Could not save the chat: {e}")
        ui.info(note)
        return True
    if command == "/diff":
        ui.info(context.git_diff(agent.config.root))
        return True
    if command == "/undo":
        reverted = agent.history.undo_last_turn()
        if not reverted:
            ui.info("Nothing to undo.")
        else:
            listing = ", ".join(str(shown(agent.config.root, p)) for p in reverted)
            ui.info(f"Reverted {len(reverted)} file(s): {listing}")
        return True
    if command == "/plan":
        agent.config.read_only = not agent.config.read_only
        mode = "ON (read-only: edits and shell disabled)" if agent.config.read_only else "OFF"
        ui.info(f"Plan mode: {mode}")
        return True
    if command == "/reasoning":
        if not arg:
            ui.info(f"Reasoning effort: {agent.config.reasoning_effort or 'default'}")
            return True
        lower = arg.lower()
        if lower in ("off", "none", "default"):
            agent.config.reasoning_effort = None
            ui.info("Reasoning effort: default")
            return True
        if lower not in REASONING_LEVELS:
            ui.error(f"Choose one of: {', '.join(REASONING_LEVELS)}, or off.")
            return True
        agent.config.reasoning_effort = lower
        ui.info(f"Reasoning effort: {lower}")
        return True
    if command == "/sessions":
        found = sessions.list_sessions(agent.config.root)
        if not found:
            ui.info("No saved chats for this folder.")
            return True
        if not arg:
            lines = [
                f"{idx}. {s.name}  ({s.message_count} msgs)  {s.preview}"
                for idx, s in enumerate(found, 1)
            ]
            ui.info("\n".join(lines))
            return True
        try:
            chosen = found[int(arg) - 1]
            loaded = sessions.load(chosen.path)
        except (ValueError, IndexError, OSError, KeyError, TypeError):
            ui.error(f"Invalid session number {arg!r}. Run /sessions to see options.")
            return True
        agent.messages[:] = loaded
        agent.last_prompt_tokens = 0
        state.session = chosen.path
        ui.info(f"Loaded session {chosen.name} ({len(loaded)} messages).")
        return True
    if command.startswith("/") and "/" not in command[1:]:
        ui.error(f"Unknown command {command}. /help lists commands.")
        return True
    return None
