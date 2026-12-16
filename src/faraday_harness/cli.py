"""Command line entry point and interactive chat loop."""

import argparse
import signal
import sys
from pathlib import Path

from faraday_harness.config import PROVIDERS, REASONING_LEVELS, Config
from faraday_harness.core.agent import Agent
from faraday_harness.core.client import APIError, make_client
from faraday_harness.interface import commands
from faraday_harness.interface.plain import make_ui
from faraday_harness.storage import sessions


def ask(agent: Agent, session: Path, text: str) -> bool:
    """Send one message and save the chat. Returns False if it failed."""
    before = list(agent.messages)
    failed = False
    try:
        agent.send(text)
    except APIError as e:
        agent.ui.error(str(e))
        failed = True
    except KeyboardInterrupt:
        if getattr(agent, "last_turn_completed_steps", False) or len(agent.messages) > len(before):
            agent.ui.error("Interrupted. Earlier completed tool steps were kept in the chat.")
        else:
            agent.ui.error("Interrupted. That message was dropped from the chat.")
        failed = True
    if agent.messages and agent.messages != before:
        try:
            sessions.save(session, agent.config.root, agent.messages)
        except OSError as e:
            agent.ui.error(f"Could not save the chat: {e}")
    return not failed


def status(agent: Agent) -> str:
    folder = str(agent.config.root).replace(str(Path.home()), "~", 1)
    parts: list[str] = []
    if agent.config.auto_approve:
        parts.append("APPROVALS OFF (--yes)")
    elif agent.config.auto_edit or agent.policy.allow_edits_in_root:
        parts.append("AUTO-EDIT")
    if agent.config.read_only:
        parts.append("PLAN")
    model_label = agent.config.model
    if agent.config.reasoning_effort:
        model_label += f" ({agent.config.reasoning_effort})"
    parts.append(model_label)
    parts.append(commands.usage_text(agent))
    # The folder comes last because a narrow window cuts off the end.
    parts.append(folder)
    return "  ·  ".join(parts)


def chat(agent: Agent, session: Path) -> None:
    ui = agent.ui
    state = commands.CommandState(session=session)
    while True:
        try:
            text = ui.read(status(agent), commands.completions(state)).strip()
        except KeyboardInterrupt:
            ui.note("Ctrl-D or /exit quits")
            continue
        except EOFError:
            return
        if not text:
            continue
        outcome = commands.handle(text, agent, state)
        if outcome is False:
            return
        if outcome is None:
            ask(agent, state.session, text)


def parse_args():
    parser = argparse.ArgumentParser(
        prog="faraday-harness", description="Faraday Harness — a small coding agent"
    )
    parser.add_argument("prompt", nargs="*", help="answer this and exit; omit to chat")
    parser.add_argument("-m", "--model", help="model id")
    parser.add_argument(
        "--provider", choices=[*PROVIDERS], help="where the model runs (default groq)"
    )
    parser.add_argument(
        "-c", "--continue", dest="resume", action="store_true",
        help="carry on the last chat from this folder",
    )  # fmt: skip
    parser.add_argument(
        "--yes",
        action="store_true",
        help="skip every approval: file changes, shell commands, files outside this folder",
    )
    parser.add_argument(
        "--auto-edit",
        action="store_true",
        help="auto-approve file edits and writes inside the working directory",
    )
    parser.add_argument(
        "--plan",
        action="store_true",
        help="start in read-only plan mode (disable edits and shell commands)",
    )
    parser.add_argument(
        "--max-steps",
        type=int,
        help="maximum model/tool steps per user turn (default 25)",
    )
    parser.add_argument(
        "--max-context",
        type=int,
        help="context token budget before auto-compaction triggers (default 64000)",
    )
    parser.add_argument(
        "--no-auto-compact",
        action="store_true",
        help="disable automatic context compaction when approaching the token budget",
    )
    parser.add_argument(
        "--reasoning",
        choices=[*REASONING_LEVELS, "off"],
        help="reasoning effort for reasoning-capable models",
    )
    parser.add_argument("--models", action="store_true", help="list available models and exit")
    return parser.parse_args()


def main():
    args = parse_args()
    # Exit normally if the terminal closes, so a running shell command is stopped too.
    for number in (signal.SIGHUP, signal.SIGTERM):
        signal.signal(number, lambda number, frame: sys.exit(128 + number))
    try:
        config = Config.from_env(
            args.model,
            args.yes,
            provider=args.provider,
            auto_edit=args.auto_edit,
            read_only=args.plan,
            max_steps=args.max_steps,
            max_context_tokens=args.max_context,
            auto_compact=not args.no_auto_compact,
            reasoning_effort=args.reasoning,
        )
    except ValueError as e:
        sys.exit(str(e))
    ui = make_ui(sessions.folder().parent / "history", root=config.root)
    client = make_client(config, ui.note)
    if args.models:
        sys.exit(0 if commands.list_models(client, ui) else 1)

    session, messages = sessions.new_path(), []
    if args.resume:
        if found := sessions.latest(config.root):
            session, messages = found
            ui.note(f"continuing a chat with {len(messages)} messages")
        else:
            ui.note("no earlier chat in this folder, starting a new one")

    agent = Agent(config, client, ui, messages)
    if args.prompt:
        sys.exit(0 if ask(agent, session, " ".join(args.prompt)) else 1)
    ui.welcome(config.model, config.root)
    if messages:
        question = next((m["content"] for m in reversed(messages) if m["role"] == "user"), "")
        last_answer = str(messages[-1].get("content", ""))
        ui.replay(question, last_answer)
    chat(agent, session)
