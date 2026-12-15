import io
from types import SimpleNamespace

import pytest
from rich.console import Console
from rich.text import Text

from faraday_harness.interface import commands, logo
from faraday_harness.interface.terminal import TerminalUI


def shown(width, **options):
    console = Console(file=io.StringIO(), width=width, **options)
    logo.show(console, [Text("title"), Text("model"), Text("/a/long/folder" * 9), Text("hint")])
    return console.file.getvalue()


def test_cage_is_rectangular():
    assert {len(line) for line in logo.CAGE} == {logo.WIDTH}
    assert len(set(logo.PATH)) == len(logo.PATH) == 2 * (logo.WIDTH + logo.HEIGHT) - 4


@pytest.mark.parametrize("width", [10, 40, 60, 120])
def test_fits_any_width(width):
    lines = shown(width).splitlines()
    assert all(len(line) <= width for line in lines)
    assert any("title" in line for line in lines)
    assert len(lines) == (8 if 35 <= width < 59 else 4)


def test_animation_can_be_turned_off(monkeypatch):
    def sleep(seconds):
        raise AssertionError("animated")

    monkeypatch.setattr(logo.time, "sleep", sleep)
    monkeypatch.setenv("FARADAY_ANIMATION", "off")
    assert "title" in shown(100, force_terminal=True)


def test_logo_command_loops_until_interrupted(monkeypatch, tmp_path):
    clock = iter(range(100))  # each frame is far longer than one normal animation
    frames = []

    def sleep(seconds):
        frames.append(seconds)
        if len(frames) == 5:
            raise KeyboardInterrupt

    monkeypatch.setattr(logo, "time", SimpleNamespace(monotonic=lambda: next(clock), sleep=sleep))
    monkeypatch.setattr(logo, "SECONDS", 0.5)
    monkeypatch.delenv("FARADAY_ANIMATION", raising=False)
    console = Console(file=io.StringIO(), width=100, force_terminal=True, no_color=False)
    agent = SimpleNamespace(
        ui=TerminalUI(tmp_path / "history", console),
        config=SimpleNamespace(model="some-model", root=tmp_path),
    )
    state = commands.CommandState(session=tmp_path / "chat.json")
    assert commands.handle("/logo", agent, state) is True
    assert len(frames) == 5
    assert "some-model" in console.file.getvalue()


def test_looping_spark_laps_the_cage_and_keeps_letters_lit():
    lap = len(logo.PATH)
    assert logo.cell_color(0, 5, 5 + lap, loop=True) == logo.SPARK
    assert logo.cell_color(0, 5, 5 + lap) == logo.WIRE
    assert logo.cell_color(1, 5, 4 + lap, loop=True) != logo.UNLIT


def test_cage_is_symmetrical():
    for edge in (logo.CAGE[0], logo.CAGE[-1]):
        assert edge[1:-1] == edge[1:-1][::-1]
