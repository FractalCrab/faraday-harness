"""Keyless text and news search via DDGS."""

from ddgs import DDGS
from ddgs.exceptions import DDGSException

from faraday_harness.integrations.search_common import (
    DEFAULT_LIMIT,
    DEFAULT_TIMEOUT,
    MAX_LIMIT,
    SearchReport,
    SearchResult,
)

TIMES = {"": None, "day": "d", "month": "m", "year": "y"}
# Brave is left out: it hides result addresses behind relative /go/ links that cannot be opened.
TEXT_BACKENDS = "duckduckgo,mojeek,startpage,yahoo,wikipedia,grokipedia"


def search_web(
    query: str, *, limit: int = DEFAULT_LIMIT, categories: str = "", time_range: str = ""
) -> SearchReport:
    query = query.strip()
    category = categories.strip().lower() or "general"
    time_range = time_range.strip().lower()
    if not query:
        raise ValueError("Search query must not be empty.")
    if category not in ("general", "news"):
        raise ValueError(
            "DDGS supports general or news. For other categories set FARADAY_SEARCH_PROVIDER=searxng."
        )
    if time_range not in TIMES:
        raise ValueError("time_range must be day, month or year.")
    limit = max(1, min(int(limit), MAX_LIMIT))
    report = SearchReport(query)
    try:
        client = DDGS(timeout=DEFAULT_TIMEOUT)
        options = {"max_results": limit, "timelimit": TIMES[time_range]}
        if category == "news":
            rows = client.news(query, **options)
        else:
            rows = client.text(query, backend=TEXT_BACKENDS, **options)
    except DDGSException as exc:
        if str(exc) == "No results found.":
            return report
        raise ValueError(f"DDGS search failed: {exc}") from exc

    seen = set()
    for row in rows:
        url = (row.get("href") or row.get("url") or "").strip()
        if not url.startswith(("https://", "http://")) or url in seen:
            continue
        seen.add(url)
        report.results.append(
            SearchResult(
                title=" ".join((row.get("title") or "").split()) or url,
                url=url,
                content=" ".join((row.get("body") or "").split()),
                published_date=row.get("date") or "",
                category=category,
            )
        )
        if len(report.results) >= limit:
            break
    if rows and not report.results:
        raise ValueError("DDGS search returned no usable links. Try again later or use SearXNG.")
    return report
