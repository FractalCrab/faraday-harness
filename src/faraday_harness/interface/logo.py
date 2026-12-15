"""The startup logo: a Faraday cage with a spark running around it, and a matching spinner."""

import os
import sys
import termios
import time
from contextlib import contextmanager

from rich.console import Group
from rich.live import Live
from rich.progress import ProgressColumn
from rich.text import Text

LETTERS = {
    "F": ("█▀▀", "█▀ "),
    "A": ("▄▀█", "█▀█"),
    "R": ("█▀█", "█▀▄"),
    "D": ("█▀▄", "█▄▀"),
    "Y": ("█▄█", " █ "),
}
NAME = [" ".join(LETTERS[letter][row] for letter in "FARADAY") for row in (0, 1)]
INNER = len(NAME[0]) + 4
WIDTH = INNER + 2
CAGE = [
    "╭" + "".join("┬" if i % 4 == 3 else "─" for i in range(INNER)) + "╮",
    f"│  {NAME[0]}  │",
    f"│  {NAME[1]}  │",
    "╰" + "".join("┴" if i % 4 == 3 else "─" for i in range(INNER)) + "╯",
]
HEIGHT = len(CAGE)
# The cells of the cage, clockwise from the top left: the path the spark takes.
PATH = [
    *((0, x) for x in range(WIDTH)),
    *((y, WIDTH - 1) for y in range(1, HEIGHT - 1)),
    *((HEIGHT - 1, x) for x in reversed(range(WIDTH))),
    *((y, 0) for y in reversed(range(1, HEIGHT - 1))),
]
STEP = {cell: number for number, cell in enumerate(PATH)}

SECONDS = 1.2
FRAMES_PER_SECOND = 30
TRAIL = 12  # cells behind the spark that still glow
GLOW = 5  # columns over which a letter cools down after lighting up

SPARK = (255, 244, 170)
LEFT, RIGHT = (0, 200, 255), (130, 100, 255)  # the name fades from one to the other
WIRE = (70, 110, 150)
UNLIT = (70, 75, 85)


def blend(start, end, amount):
    amount = min(max(amount, 0), 1)
    return tuple(round(a + (b - a) * amount) for a, b in zip(start, end))


def cell_color(row, column, spark, loop=False):
    """Color one cell, given how many steps the spark has taken. A looping spark laps the cage."""

    def steps_behind(start):
        behind = spark - start
        return behind % len(PATH) if loop and behind >= 0 else behind

    if (row, column) in STEP:
        behind = steps_behind(STEP[row, column])
        return UNLIT if behind < 0 else blend(SPARK, WIRE, behind / TRAIL)
    behind = steps_behind(column)  # a letter lights up as the spark passes above it
    settled = blend(LEFT, RIGHT, column / WIDTH)
    return UNLIT if behind < 0 else blend(SPARK, settled, behind / GLOW)


def draw(progress, info=(), loop=False):
    """Draw the logo with text beside it. Progress runs from 0 to 1, or onwards in a loop."""
    spark = progress * (len(PATH) + TRAIL)
    lines = []
    for row, characters in enumerate(CAGE):
        line = Text(no_wrap=True, overflow="ellipsis")
        for column, character in enumerate(characters):
            red, green, blue = cell_color(row, column, spark, loop)
            line.append(character, f"rgb({red},{green},{blue})")
        if row < len(info):
            line.append("  ").append_text(info[row])
        lines.append(line)
    if loop:
        lines.append(Text("Ctrl-C to stop", "dim"))
    return Group(*lines)


def show(console, info, loop=False):
    """Print the logo, animated unless that is turned off or does not suit the terminal.

    With loop, the animation runs until Ctrl-C.
    """
    if console.width < WIDTH + 24:  # too narrow for text beside the logo
        if console.width >= WIDTH:
            play(console, (), loop)
        for line in info:
            console.print(line, no_wrap=True, overflow="ellipsis")
    else:
        play(console, info, loop)


def play(console, info, loop=False):
    setting = os.environ.get("FARADAY_ANIMATION", "").strip().lower()
    if not console.is_terminal or console.no_color or setting in ("off", "0", "false", "no"):
        console.print(draw(1, info))
        return
    with (
        quiet_keys(),
        Live(draw(0, info, loop), console=console, auto_refresh=False) as live,
    ):
        started = time.monotonic()
        try:
            while (progress := (time.monotonic() - started) / SECONDS) < 1 or loop:
                live.update(draw(progress, info, loop), refresh=True)
                time.sleep(1 / FRAMES_PER_SECOND)
        except KeyboardInterrupt:
            pass  # Ctrl-C skips to the end
        live.update(draw(1, info), refresh=True)


@contextmanager
def quiet_keys():
    """Stop keys typed during the animation from showing up in it. They are not lost."""
    try:
        before = termios.tcgetattr(sys.stdin)
    except (termios.error, OSError, ValueError):  # not a terminal
        yield
        return
    quiet = before[:]
    quiet[3] &= ~termios.ECHO
    termios.tcsetattr(sys.stdin, termios.TCSANOW, quiet)
    try:
        yield
    finally:
        termios.tcsetattr(sys.stdin, termios.TCSANOW, before)


class SparkColumn(ProgressColumn):
    """A spinner: the spark running back and forth along a wire."""

    CELLS = 5

    def render(self, task):
        turn = 2 * (self.CELLS - 1)
        position = int((task.elapsed or 0) * 10) % turn
        spark = min(position, turn - position)
        wire = Text()
        for cell in range(self.CELLS):
            red, green, blue = blend(SPARK, WIRE, abs(cell - spark) / 2)
            wire.append("━" if cell == spark else "─", f"rgb({red},{green},{blue})")
        return wire
