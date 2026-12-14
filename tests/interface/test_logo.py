import io

import pytest
from rich.console import Console
from rich.text import Text

from faraday_harness.interface import logo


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


def test_cage_is_symmetrical():
    for edge in (logo.CAGE[0], logo.CAGE[-1]):
        assert edge[1:-1] == edge[1:-1][::-1]
