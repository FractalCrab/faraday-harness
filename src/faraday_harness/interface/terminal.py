"""The interface for terminals: live Markdown, progress, and a richer prompt.

It prints into the normal scrollback instead of taking over the screen, so
scrolling, selecting and copying work as usual.
"""

import re
import sys
import termios
from pathlib import Path

from markdown_it import MarkdownIt
from prompt_toolkit import PromptSession
from prompt_toolkit.completion import Completer, Completion
from prompt_toolkit.enums import DEFAULT_BUFFER
from prompt_toolkit.filters import has_focus
from prompt_toolkit.history import FileHistory, InMemoryHistory
from prompt_toolkit.key_binding import KeyBindings
from prompt_toolkit.styles import Style
from rich.console import Console, Group
from rich.live import Live
from rich.markdown import CodeBlock, Markdown, TextElement
from rich.padding import Padding
from rich.panel import Panel
from rich.progress import Progress, TextColumn, TimeElapsedColumn
from rich.segment import Segment
from rich.syntax import Syntax
from rich.text import Text

from faraday_harness.interface import formulas, logo
from faraday_harness.interface.common import parse_answer, printable
from faraday_harness.tools.paths import list_workspace_files

RESULT_LINES = 5
FORMULAS = {"$$": "$$", r"\[": r"\]"}  # how a formula on its own lines starts and ends
FENCE = re.compile(r" {0,3}(`{3,}|~{3,})")
_EXIT_CODE = re.compile(r"^exit code (\d+)$")
_AT_MENTION = re.compile(r"(?:^|\s)@([^\s]*)$")
# html=False shows HTML tags as text; Rich would otherwise drop them.
PARSER = formulas.add_to(
    MarkdownIt("commonmark", {"html": False}).enable(["strikethrough", "table"])
)
PROMPT_STYLE = Style.from_dict({"bottom-toolbar": "noreverse ansibrightblack"})


def _is_failure(output: str) -> bool:
    if output.startswith(("Error", "Stopped after")):
        return True
    first = output.splitlines()[0] if output else ""
    if match := _EXIT_CODE.match(first):
        return int(match[1]) != 0
    return False


class TerminalUI:
    def __init__(self, history, console=None, root=None):
        self.console = console or Console(highlight=False)
        self.display = None  # the spinner or the unfinished end of an answer
        self._busy_task = None
        self._seen_reasoning = False
        self.replying = False
        self.pending = ""  # text not yet printed for good
        self.current = ("", "")  # name and arguments of the running tool
        self.after_tool = False  # tool lines in a row are printed without gaps
        self.history = history
        self.root = root
        self.session = None
        self.completer = InputCompleter(root)

    # Used by the agent

    def busy(self, label):
        self.stop()
        self._seen_reasoning = False
        self.display = Progress(
            logo.SparkColumn(),
            TextColumn("{task.description}", style="dim", markup=False),
            TimeElapsedColumn(),
            TextColumn("Ctrl-C to stop", style="dim"),
            console=self.console,
            transient=True,
        )
        self._busy_task = self.display.add_task(label, total=None)
        self.display.start()

    def reasoning(self, text):
        if (
            text
            and not self._seen_reasoning
            and isinstance(self.display, Progress)
            and self._busy_task is not None
        ):
            self._seen_reasoning = True
            self.display.update(self._busy_task, description="Reasoning")

    def write(self, text):
        if not self.replying:
            self.stop()
            self.replying = True
            self.display = Live(
                get_renderable=self._unfinished,
                console=self.console,
                refresh_per_second=12,
                transient=True,
            )
            self.display.start()
        finished, self.pending = split_blocks(self.pending + printable(text))
        self._print_markdown(finished)

    def stop(self):
        if self.display:
            rest, self.pending = self.pending, ""
            self.display.stop()
            self._print_markdown(rest)
        self.display, self._busy_task, self.replying = None, None, False
        self._seen_reasoning = False

    def tool(self, name, summary):
        # Drop empty arguments and the first argument's name: "path=src" reads as "src".
        summary = re.sub(r"\b\w+=(?=  |$)", "", printable(summary))
        self.current = printable(name), re.sub(r"^\w+=", "", summary.strip())
        self.busy(" ".join(self.current)[: max(self.console.width - 35, 20)])

    def result(self, output):
        """Print one line per tool call, plus a few lines of output if it failed."""
        self.stop()
        (name, summary), self.current = self.current, ("", "")
        lines = printable(output).splitlines()
        failed = _is_failure(output)
        if output.startswith("The user declined"):
            detail = "declined"
        elif failed:
            detail = "failed"
            if name == "web_fetch" and (status := re.search(r"HTTP [0-9]{3}\b", lines[0])):
                detail = status.group()
        else:
            count = len(lines) - bool(lines and _EXIT_CODE.match(lines[0]))
            detail = f"{count} line{'' if count == 1 else 's'}"
        if not self.after_tool:
            self.console.print()
        self.after_tool = True
        room = self.console.width - len(name) - len(detail) - 6
        label = Text(summary)
        label.truncate(max(room, 10), overflow="ellipsis")
        line = Text.assemble(("* ", "cyan"), (name, "bold"), " ", label)
        line.append(f"  {detail}", "red" if failed else "dim")
        self.console.print(line, no_wrap=True, overflow="ellipsis")
        if not failed:
            return

        # Long shell failures end with the part that matters, such as a traceback.
        if len(lines) > RESULT_LINES and _EXIT_CODE.match(lines[0]):
            omitted = len(lines) - RESULT_LINES
            lines = [lines[0], f"… {omitted} lines omitted …", *lines[-(RESULT_LINES - 1) :]]
        elif len(lines) > RESULT_LINES:
            lines = [*lines[:RESULT_LINES], f"… {len(lines) - RESULT_LINES} more lines"]
        for text in lines:
            self.console.print(Text(f"    {text}", "red"), no_wrap=True, overflow="ellipsis")

    def approve(self, name, details, *, allow_always=False):
        self.stop()
        body = Text(overflow="fold")
        for number, line in enumerate(printable(details).splitlines()):
            if number == 0 and line.startswith("OUTSIDE "):
                color = "bold red"
            else:
                color = {"+": "green", "-": "red", "@": "cyan"}.get(line[:1], "")
            body.append(line + "\n", color)
        body.rstrip()
        title = Text(f"Allow {printable(name)}?", "bold yellow")
        self.console.print(Panel(body, title=title, title_align="left", border_style="yellow"))
        # Drop keys pressed earlier, so they cannot answer a question not yet seen.
        termios.tcflush(sys.stdin, termios.TCIFLUSH)
        prompt_text = (
            "y = yes, a = always this session, Enter = no, or say what to do instead: "
            if allow_always
            else "y = yes, Enter = no, or say what to do instead: "
        )
        question = [("ansiyellow", prompt_text)]
        try:
            decision, message = parse_answer(PromptSession().prompt(question))
        except EOFError:
            decision, message = "no", ""
        self.after_tool = True  # keep the result right below the prompt
        if decision in ("yes", "always"):
            self.busy("Running")
        return decision, message

    # Used by the command line

    def welcome(self, model, root, loop=False):
        folder = str(root).replace(str(Path.home()), "~", 1)
        info = [
            Text("Faraday", "bold"),
            Text(printable(model), "cyan"),
            Text(printable(folder), "dim"),
            Text("/help for commands, @ for files", "dim"),
        ]
        logo.show(self.console, info, loop)

    def replay(self, question, answer):
        self.console.print()
        self.console.print(Text(f"› {printable(question)}", "dim"))
        self._print_markdown(printable(answer))

    def read(self, status, words):
        self.completer.refresh(words)
        self.after_tool = False
        self.session = self.session or self._make_session()
        self.console.print()
        return self.session.prompt([("ansicyan bold", "› ")], bottom_toolbar=f" {status}")

    def info(self, text):
        self.console.print(Text(printable(text)))

    def note(self, text):
        self.console.print(Text(printable(text), "dim italic"))

    def error(self, text):
        self.console.print(Text(printable(text), "red"))

    # Helpers

    def _print_markdown(self, text):
        if text.strip():
            self.after_tool = False
            self.console.print()
            self.console.print(Trimmed(render(text)))

    def _unfinished(self):
        return Group("", Trimmed(render(self.pending), fit_screen=True))

    def _make_session(self):
        try:
            self.history.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
            self.history.touch(mode=0o600)
            history = FileHistory(self.history)
        except OSError:
            history = InMemoryHistory()
        return PromptSession(
            history=history,
            completer=self.completer,
            key_bindings=key_bindings(),
            multiline=True,
            prompt_continuation="  ",
            reserve_space_for_menu=6,
            style=PROMPT_STYLE,
        )


def key_bindings():
    keys = KeyBindings()

    @keys.add("enter", filter=has_focus(DEFAULT_BUFFER))
    def send(event):
        event.current_buffer.validate_and_handle()

    @keys.add("escape", "enter")
    @keys.add("c-j")
    def new_line(event):
        event.current_buffer.insert_text("\n")

    return keys


class InputCompleter(Completer):
    """Completes / commands at the start of a message and @path workspace files anywhere."""

    def __init__(self, root=None):
        self.root = root
        self.words: dict[str, str] = {}
        self._files: list[str] | None = None

    def refresh(self, words: dict[str, str]) -> None:
        self.words = words
        self._files = None  # lazily repopulated if the user types @

    def _workspace_files(self) -> list[str]:
        if self._files is None:
            self._files = list_workspace_files(self.root) if self.root else []
        return self._files

    def get_completions(self, document, complete_event):
        typed = document.text_before_cursor
        if typed.startswith("/"):
            for word, meaning in self.words.items():
                if word.startswith(typed) and word != typed:
                    yield Completion(word, -len(typed), display_meta=meaning)
            return
        if self.root and (match := _AT_MENTION.search(typed)):
            fragment = match[1]
            lower = fragment.lower()
            for rel_path in self._workspace_files():
                if lower in rel_path.lower():
                    yield Completion(f"@{rel_path}", -(len(fragment) + 1))


class Trimmed:
    """Drops blank lines at both ends and, with fit_screen, all but the last screenful."""

    def __init__(self, content, fit_screen=False):
        self.content = content
        self.fit_screen = fit_screen

    def __rich_console__(self, console, options):
        lines = console.render_lines(self.content, options, pad=False)
        filled = [i for i, line in enumerate(lines) if any(s.text.strip() for s in line)]
        lines = lines[filled[0] : filled[-1] + 1] if filled else []
        if self.fit_screen:
            lines = lines[-max(console.height - 3, 1) :]
        for line in lines:
            yield from line
            yield Segment.line()


class PlainCodeBlock(CodeBlock):
    """Code without Rich's padding, which would end up in copied text."""

    def __rich_console__(self, console, options):
        code = str(self.text).rstrip()
        yield Syntax(code, self.lexer_name, theme="ansi_dark", word_wrap=True)


class Formula(TextElement):
    """A formula on its own line, already converted to text."""

    def __rich_console__(self, console, options):
        yield Padding(self.text, (0, 0, 0, 4), expand=False)


class Answer(Markdown):
    elements = Markdown.elements | {
        "fence": PlainCodeBlock,
        "code_block": PlainCodeBlock,
        "formula": Formula,
    }


def render(text):
    # hyperlinks=False prints link addresses, so a label cannot disguise one.
    markdown = Answer(text, hyperlinks=False)
    markdown.parsed = PARSER.parse(text)
    return markdown


def split_blocks(text):
    """Split Markdown into (finished blocks, the part that may still change).

    Blocks end at a blank line, except inside a code fence or a formula, or when the
    next line is indented and so may belong to the same list item.
    """
    fence, formula, blank, position, end = None, None, False, 0, 0
    for line in text.splitlines(keepends=True):
        if blank and fence is None and formula is None and line.strip() and not line[0].isspace():
            end = position
        if line.endswith("\n"):
            marker = FENCE.match(line)
            if fence is None:
                fence = marker[1] if marker else None
            elif marker and marker[1].startswith(fence) and line.strip() == marker[1]:
                fence = None
        if fence is None:
            start = line.strip()[:2]
            if formula is None and start in FORMULAS:
                formula = FORMULAS[start]
                line_rest = line.strip()[2:]
            else:
                line_rest = line
            if formula and formula in line_rest:
                formula = None
        blank = not line.strip()
        position += len(line)
    return text[:end], text[end:]
