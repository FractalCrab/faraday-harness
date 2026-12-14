"""Read public pages as Markdown."""

from pathlib import Path

from faraday_harness.integrations.web_fetch import fetch_page
from faraday_harness.tools.registry import tool


@tool(
    "Read a public webpage as Markdown. Use for known URLs and web_search results.",
    category="web",
    url="Public HTTP or HTTPS page URL",
    section="Optional case-insensitive substring of a heading to read with its subsections",
    max_chars="Maximum body characters, default 6000, capped at 12000",
)
def web_fetch(root: Path, url: str, section: str = "", max_chars: int = 6000) -> str:
    return fetch_page(url, section, max_chars)
