"""Web and news search through the Exa API. Needs EXA_API_KEY."""

import json
import os
import urllib.error
import urllib.request
from datetime import UTC, datetime, timedelta

from faraday_harness.integrations.search_common import (
    DEFAULT_LIMIT,
    DEFAULT_TIMEOUT,
    EXA_KEY_VAR,
    MAX_LIMIT,
    SearchReport,
    SearchResult,
)

URL = "https://api.exa.ai/search"
DAYS = {"day": 1, "month": 31, "year": 365}
SNIPPET_CHARS = 300  # per result, to keep searches small on models with low token limits


def _request(body: dict) -> list[dict]:
    key = os.environ.get(EXA_KEY_VAR, "").strip()
    if not key:
        raise ValueError(f"{EXA_KEY_VAR} is not set. Create a key at https://dashboard.exa.ai.")
    request = urllib.request.Request(
        URL,
        data=json.dumps(body).encode(),
        headers={
            "x-api-key": key,
            "Content-Type": "application/json",
            "User-Agent": "faraday-search/1.0",
        },
    )
    try:
        with urllib.request.urlopen(request, timeout=DEFAULT_TIMEOUT) as response:
            return list(json.load(response)["results"])
    except urllib.error.HTTPError as e:
        raise ValueError(_explain(e)) from None
    except OSError as e:
        raise ValueError(f"Could not reach Exa: {e}") from None
    except (ValueError, KeyError, TypeError):
        raise ValueError("Exa sent an unexpected reply.") from None


def _explain(error: urllib.error.HTTPError) -> str:
    if error.code == 401:
        return f"{EXA_KEY_VAR} was rejected by Exa. Check the key."
    if error.code == 402:
        return "Exa is out of credits. Set FARADAY_SEARCH_PROVIDER=ddgs to search without it."
    if error.code in (429, 503):
        return "Exa is busy or rate limited. Try again shortly."
    try:
        detail = str(json.load(error)["error"])[:200]
    except (OSError, ValueError, KeyError, TypeError):
        detail = "no details"
    return f"Exa search failed with HTTP {error.code}: {detail}"


def search_web(
    query: str, *, limit: int = DEFAULT_LIMIT, categories: str = "", time_range: str = ""
) -> SearchReport:
    query = query.strip()
    category = categories.strip().lower() or "general"
    time_range = time_range.strip().lower()
    if not query:
        raise ValueError("Search query must not be empty.")
    if category not in ("general", "news"):
        raise ValueError("Exa search supports general or news.")
    if time_range and time_range not in DAYS:
        raise ValueError("time_range must be day, month or year.")
    body = {
        "query": query,
        "type": "lite",  # the cheapest search type
        "numResults": max(1, min(int(limit), MAX_LIMIT)),
        "contents": {"highlights": {"maxCharacters": SNIPPET_CHARS}},
    }
    if category == "news":
        body["category"] = "news"
    if time_range:
        start = datetime.now(UTC) - timedelta(days=DAYS[time_range])
        body["startPublishedDate"] = f"{start:%Y-%m-%dT%H:%M:%SZ}"

    report = SearchReport(query)
    seen = set()
    for row in _request(body):
        url = str(row.get("url") or "").strip()
        if not url.startswith(("https://", "http://")) or url in seen:
            continue
        seen.add(url)
        report.results.append(
            SearchResult(
                title=" ".join(str(row.get("title") or "").split()) or url,
                url=url,
                content=" ... ".join(" ".join(h.split()) for h in row.get("highlights") or []),
                published_date=str(row.get("publishedDate") or "")[:10],
                category=category,
            )
        )
    return report
