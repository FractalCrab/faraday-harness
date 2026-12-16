"""Provider selection and CLI for Faraday web search."""

import argparse
import os
import sys

from faraday_harness.integrations import searxng
from faraday_harness.integrations.search_common import (
    DEFAULT_LIMIT,
    EXA_KEY_VAR,
    MAX_LIMIT,
    VALID_TIME_RANGES,
    SearchReport,
    format_results,
)


def default_provider() -> str:
    """Use the configured provider, else Exa when it has a key, else DDGS."""
    if chosen := os.getenv("FARADAY_SEARCH_PROVIDER", "").strip():
        return chosen
    return "exa" if os.getenv(EXA_KEY_VAR, "").strip() else "ddgs"


def search_web(
    query: str,
    *,
    provider: str | None = None,
    limit: int = DEFAULT_LIMIT,
    categories: str = "",
    time_range: str = "",
    language: str = "",
    engines: str = "",
    base_url: str | None = None,
) -> SearchReport:
    if provider is None:
        provider = "searxng" if base_url else default_provider()
    provider = provider.strip().lower()
    if provider == "searxng":
        return searxng.search_web(
            query,
            limit=limit,
            categories=categories,
            time_range=time_range,
            language=language,
            engines=engines,
            base_url=base_url,
        )
    if provider not in ("exa", "ddgs"):
        raise ValueError("FARADAY_SEARCH_PROVIDER must be exa, ddgs or searxng.")
    if language or engines or base_url:
        raise ValueError("--language, --engines and --url require --provider searxng.")
    if provider == "exa":
        from faraday_harness.integrations import exa as chosen
    else:
        from faraday_harness.integrations import ddgs as chosen

    return chosen.search_web(query, limit=limit, categories=categories, time_range=time_range)


def main(argv: list[str] | None = None, *, provider: str | None = None) -> int:
    parser = argparse.ArgumentParser(
        prog="faraday-search",
        description="Search the web using Exa (default with EXA_API_KEY), DDGS or SearXNG.",
    )
    if provider is None:
        parser.add_argument(
            "--provider",
            choices=("exa", "ddgs", "searxng"),
            help="Override FARADAY_SEARCH_PROVIDER",
        )
    parser.add_argument("query", nargs="+", help="Search query")
    parser.add_argument(
        "-n",
        "--limit",
        type=int,
        default=DEFAULT_LIMIT,
        help=f"Maximum results to return, 1-{MAX_LIMIT} (default: {DEFAULT_LIMIT})",
    )
    parser.add_argument(
        "-c",
        "--categories",
        default="",
        help="Exa and DDGS: general or news. SearXNG: e.g. 'general', 'it', 'news', 'science'",
    )
    parser.add_argument(
        "-t",
        "--time-range",
        default="",
        choices=("", *VALID_TIME_RANGES),
        help="Optional recency filter: day, month, or year",
    )
    parser.add_argument(
        "-l",
        "--language",
        default="",
        help="SearXNG only: language code (e.g. 'en', 'all')",
    )
    parser.add_argument(
        "-e",
        "--engines",
        default="",
        help="SearXNG only: comma-separated engines (e.g. 'duckduckgo,wikipedia')",
    )
    parser.add_argument(
        "--url",
        default=None,
        help=f"Select SearXNG with this base URL (default: $SEARXNG_URL or {searxng.DEFAULT_SEARXNG_URL})",
    )
    args = parser.parse_args(argv)
    try:
        report = search_web(
            " ".join(args.query),
            provider=provider or args.provider,
            limit=args.limit,
            categories=args.categories,
            time_range=args.time_range,
            language=args.language,
            engines=args.engines,
            base_url=args.url,
        )
    except (ValueError, searxng.SearxngError) as e:
        print(f"Error: {e}", file=sys.stderr)
        return 1
    print(format_results(report))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
