"""Cross-platform, Groq-independent web search using SearXNG (stdlib only).

Works on macOS, Linux, and Windows with Python >=3.11 and requires no API key.
Point SEARXNG_URL (or FARADAY_SEARXNG_URL) at your SearXNG instance (default:
http://localhost:8080) with `json` enabled under `search.formats` in settings.yml.

Can be imported directly or run from the command line:

    python -m faraday_harness.integrations.searxng "python 3.13 release notes" -n 5
"""

import json
import os
import urllib.error
import urllib.parse
import urllib.request

from faraday_harness.integrations.search_common import (
    DEFAULT_LIMIT,
    DEFAULT_TIMEOUT,
    MAX_LIMIT,
    VALID_TIME_RANGES,
    SearchReport,
    SearchResult,
    format_results,
)

DEFAULT_SEARXNG_URL = "http://localhost:8080"
USER_AGENT = "faraday-search/1.0"


class SearxngError(Exception):
    """Raised when SearXNG search inputs are invalid or the instance fails."""


def resolve_endpoint(base_url: str | None = None) -> str:
    """Resolve and normalize the SearXNG /search endpoint URL."""
    raw = (
        base_url
        or os.environ.get("SEARXNG_URL", "").strip()
        or os.environ.get("FARADAY_SEARXNG_URL", "").strip()
        or DEFAULT_SEARXNG_URL
    ).strip()
    if not raw:
        raise SearxngError("SearXNG URL must not be empty.")

    parsed = urllib.parse.urlparse(raw)
    if parsed.scheme not in ("http", "https") or not parsed.netloc:
        raise SearxngError(f"SEARXNG_URL must be a valid http:// or https:// URL, got {raw!r}")

    cleaned = raw.rstrip("/")
    if not cleaned.endswith("/search"):
        cleaned = f"{cleaned}/search"
    return cleaned


def _get_json(url: str, params: dict[str, str | int], timeout: float = DEFAULT_TIMEOUT) -> dict:
    query = urllib.parse.urlencode(params)
    request = urllib.request.Request(
        f"{url}?{query}",
        headers={
            "User-Agent": USER_AGENT,
            "Accept": "application/json",
        },
    )
    try:
        with urllib.request.urlopen(request, timeout=timeout) as response:
            data = json.loads(response.read().decode("utf-8", errors="replace"))
    except urllib.error.HTTPError as e:
        detail = e.read().decode("utf-8", errors="replace")[:200].strip()
        if e.code == 403:
            raise SearxngError(
                f"SearXNG returned HTTP 403 at {url}. "
                "Make sure 'json' is enabled under search.formats in your SearXNG settings.yml."
            ) from None
        suffix = f": {detail}" if detail else ""
        raise SearxngError(f"SearXNG returned HTTP {e.code}{suffix}") from None
    except (urllib.error.URLError, TimeoutError, OSError) as e:
        raise SearxngError(
            f"Could not reach SearXNG at {url}: {e}. "
            "Start your SearXNG instance or set SEARXNG_URL to its address."
        ) from None
    except ValueError as e:
        raise SearxngError(f"Invalid JSON response from SearXNG: {e}") from None

    if not isinstance(data, dict):
        raise SearxngError("Unexpected response shape from SearXNG (expected a JSON object).")
    return data


def _clean_text(value: object) -> str:
    return " ".join(str(value or "").split())


def search_web(
    query: str,
    *,
    limit: int = DEFAULT_LIMIT,
    categories: str = "",
    time_range: str = "",
    language: str = "",
    engines: str = "",
    safesearch: int | None = None,
    base_url: str | None = None,
    timeout: float = DEFAULT_TIMEOUT,
) -> SearchReport:
    """Query a SearXNG instance's JSON API and return structured search results."""
    cleaned_query = query.strip()
    if not cleaned_query:
        raise SearxngError("Search query must not be empty.")

    normalized_time = time_range.strip().lower()
    if normalized_time and normalized_time not in VALID_TIME_RANGES:
        allowed = ", ".join(VALID_TIME_RANGES)
        raise SearxngError(f"time_range must be one of {allowed}, got {time_range!r}")

    clamped_limit = max(1, min(int(limit), MAX_LIMIT))
    endpoint = resolve_endpoint(base_url)

    params: dict[str, str | int] = {"q": cleaned_query, "format": "json"}
    if categories.strip():
        params["categories"] = categories.strip()
    if normalized_time:
        params["time_range"] = normalized_time
    if language.strip():
        params["language"] = language.strip()
    if engines.strip():
        params["engines"] = engines.strip()
    if safesearch is not None:
        if safesearch not in (0, 1, 2):
            raise SearxngError(f"safesearch must be 0, 1, or 2, got {safesearch!r}")
        params["safesearch"] = safesearch

    data = _get_json(endpoint, params, timeout=timeout)

    raw_results = data.get("results") or []
    results: list[SearchResult] = []
    seen_urls: set[str] = set()
    for item in raw_results:
        if not isinstance(item, dict):
            continue
        url = str(item.get("url") or "").strip()
        title = _clean_text(item.get("title"))
        if not url or url in seen_urls:
            continue
        seen_urls.add(url)
        raw_engines = item.get("engines")
        if isinstance(raw_engines, list):
            engine_list = [str(e) for e in raw_engines if e]
        elif item.get("engine"):
            engine_list = [str(item["engine"])]
        else:
            engine_list = []
        results.append(
            SearchResult(
                title=title or url,
                url=url,
                content=_clean_text(item.get("content")),
                engines=engine_list,
                published_date=_clean_text(item.get("publishedDate")),
                category=_clean_text(item.get("category")),
            )
        )
        if len(results) >= clamped_limit:
            break

    answers: list[str] = []
    for ans in data.get("answers") or []:
        if isinstance(ans, dict):
            text = _clean_text(ans.get("answer") or ans.get("content"))
        else:
            text = _clean_text(ans)
        if text:
            answers.append(text)

    suggestions = [_clean_text(s) for s in (data.get("suggestions") or []) if _clean_text(s)]
    raw_total = data.get("number_of_results")
    number_of_results = int(raw_total) if isinstance(raw_total, int) else None

    return SearchReport(
        query=cleaned_query,
        results=results,
        answers=answers,
        suggestions=suggestions,
        number_of_results=number_of_results,
    )


def main(argv: list[str] | None = None) -> int:
    from faraday_harness.integrations.search import main as search_main

    return search_main(argv, provider="searxng")


if __name__ == "__main__":
    raise SystemExit(main())

__all__ = ["SearxngError", "format_results", "main", "resolve_endpoint", "search_web"]
