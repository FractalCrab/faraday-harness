"""Harness tool wrapper for the unified web search module."""

from pathlib import Path

from faraday_harness.integrations.search import (
    DEFAULT_LIMIT,
    MAX_LIMIT,
    format_results,
    search_web,
)
from faraday_harness.tools.registry import tool


@tool(
    "Search the web using DDGS by default or configured SearXNG.",
    category="web",
    query="Search query string",
    limit=f"Maximum number of results to return, 1-{MAX_LIMIT} (default {DEFAULT_LIMIT})",
    categories="Optional general or news. Other categories require SearXNG.",
    time_range="Optional recency filter: 'day', 'month', or 'year' (default: all time)",
)
def web_search(
    root: Path,
    query: str,
    limit: int = DEFAULT_LIMIT,
    categories: str = "",
    time_range: str = "",
) -> str:
    report = search_web(
        query,
        limit=limit,
        categories=categories,
        time_range=time_range,
    )
    return format_results(report)
