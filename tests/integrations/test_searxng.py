"""Tests for the standalone SearXNG search module and harness web_search tool."""

import io
import json
import urllib.error
import urllib.parse

import pytest

from faraday_harness import tools
from faraday_harness.config import Config
from faraday_harness.integrations import searxng

SEARXNG_SAMPLE = {
    "query": "python 3.13",
    "number_of_results": 42,
    "answers": ["Python 3.13 was released in October 2024."],
    "results": [
        {
            "title": "What's New In Python 3.13",
            "url": "https://docs.python.org/3.13/whatsnew/3.13.html",
            "content": "Summary of   release highlights\nfor Python 3.13.",
            "engines": ["duckduckgo", "brave"],
            "publishedDate": "2024-10-07",
            "category": "it",
        },
        {
            "title": "Duplicate URL should be skipped",
            "url": "https://docs.python.org/3.13/whatsnew/3.13.html",
            "content": "Duplicate",
            "engines": ["google"],
        },
        {
            "title": "Python Release 3.13.0",
            "url": "https://www.python.org/downloads/release/python-3130/",
            "content": "Official download page.",
            "engine": "bing",
        },
        {
            "title": "Third result beyond limit",
            "url": "https://example.com/third",
            "content": "Should be omitted when limit=2.",
            "engines": ["duckduckgo"],
        },
    ],
    "suggestions": ["python 3.13 release notes", "python 3.13 free threaded"],
}


class _FakeResponse:
    def __init__(self, payload):
        self._data = (
            payload if isinstance(payload, bytes) else json.dumps(payload).encode("utf-8")
        )

    def read(self):
        return self._data

    def __enter__(self):
        return self

    def __exit__(self, *args):
        return False


def _install_mock_api(monkeypatch, payload=SEARXNG_SAMPLE):
    calls: list[tuple[str, dict[str, list[str]]]] = []

    def fake_urlopen(request, timeout=15):
        parsed = urllib.parse.urlparse(request.full_url)
        params = urllib.parse.parse_qs(parsed.query)
        calls.append((f"{parsed.scheme}://{parsed.netloc}{parsed.path}", params))
        return _FakeResponse(payload)

    monkeypatch.setattr(searxng.urllib.request, "urlopen", fake_urlopen)
    return calls


def test_resolve_endpoint_and_env_precedence(monkeypatch):
    monkeypatch.delenv("SEARXNG_URL", raising=False)
    monkeypatch.delenv("FARADAY_SEARXNG_URL", raising=False)
    assert searxng.resolve_endpoint() == "http://localhost:8080/search"

    monkeypatch.setenv("FARADAY_SEARXNG_URL", "http://127.0.0.1:8888/")
    assert searxng.resolve_endpoint() == "http://127.0.0.1:8888/search"

    monkeypatch.setenv("SEARXNG_URL", "https://search.example.com/search/")
    assert searxng.resolve_endpoint() == "https://search.example.com/search"

    assert searxng.resolve_endpoint("http://override:9000") == "http://override:9000/search"


def test_search_and_format_results(monkeypatch):
    monkeypatch.delenv("SEARXNG_URL", raising=False)
    calls = _install_mock_api(monkeypatch)
    report = searxng.search_web(
        "python 3.13",
        limit=2,
        categories="it",
        time_range="year",
        language="en",
        engines="duckduckgo,brave",
        safesearch=1,
    )
    text = searxng.format_results(report)

    assert len(calls) == 1
    endpoint, params = calls[0]
    assert endpoint == "http://localhost:8080/search"
    assert params["q"] == ["python 3.13"]
    assert params["format"] == ["json"]
    assert params["categories"] == ["it"]
    assert params["time_range"] == ["year"]
    assert params["language"] == ["en"]
    assert params["engines"] == ["duckduckgo,brave"]
    assert params["safesearch"] == ["1"]

    assert len(report.results) == 2
    assert "Answers:" in text
    assert "Python 3.13 was released in October 2024." in text
    assert "1. What's New In Python 3.13 [2024-10-07 | duckduckgo, brave]" in text
    assert "Summary of release highlights for Python 3.13." in text
    assert "2. Python Release 3.13.0 [bing]" in text
    assert "Third result beyond limit" not in text
    assert "Duplicate URL" not in text


def test_empty_results_with_suggestions(monkeypatch):
    _install_mock_api(
        monkeypatch,
        payload={"query": "xyzzynotfound", "results": [], "suggestions": ["xyzzy"]},
    )
    report = searxng.search_web("xyzzynotfound")
    text = searxng.format_results(report)
    assert "No results found for 'xyzzynotfound'." in text
    assert "Suggestions: xyzzy" in text


def test_validation_and_error_hints(monkeypatch):
    with pytest.raises(searxng.SearxngError, match="empty"):
        searxng.search_web("   ")
    with pytest.raises(searxng.SearxngError, match="time_range"):
        searxng.search_web("python", time_range="decade")
    with pytest.raises(searxng.SearxngError, match="safesearch"):
        searxng.search_web("python", safesearch=5)
    with pytest.raises(searxng.SearxngError, match="http:// or https://"):
        searxng.resolve_endpoint("ftp://bad-scheme")

    def forbidden_urlopen(request, timeout=15):
        raise urllib.error.HTTPError(request.full_url, 403, "Forbidden", {}, io.BytesIO(b""))

    monkeypatch.setattr(searxng.urllib.request, "urlopen", forbidden_urlopen)
    with pytest.raises(searxng.SearxngError, match="settings.yml"):
        searxng.search_web("python")

    def down_urlopen(request, timeout=15):
        raise urllib.error.URLError("Connection refused")

    monkeypatch.setattr(searxng.urllib.request, "urlopen", down_urlopen)
    with pytest.raises(searxng.SearxngError, match="SEARXNG_URL"):
        searxng.search_web("python")

    _install_mock_api(monkeypatch, payload=b"not json")
    with pytest.raises(searxng.SearxngError, match="Invalid JSON"):
        searxng.search_web("python")


def test_standalone_cli_without_groq_key(monkeypatch, capsys):
    monkeypatch.delenv("GROQ_MY_API_KEY", raising=False)
    calls = _install_mock_api(monkeypatch)
    exit_code = searxng.main(
        ["python", "3.13", "-n", "1", "-c", "it", "--url", "http://127.0.0.1:8080"]
    )
    captured = capsys.readouterr()
    assert exit_code == 0
    assert calls[0][0] == "http://127.0.0.1:8080/search"
    assert "What's New In Python 3.13" in captured.out
    assert "Python Release 3.13.0" not in captured.out


def test_harness_web_search_tool_and_read_only_schema(tmp_path, monkeypatch):
    monkeypatch.setenv("FARADAY_SEARCH_PROVIDER", "searxng")
    _install_mock_api(monkeypatch)
    schema_names = [s["function"]["name"] for s in tools.schemas(read_only=True)]
    assert "web_search" in schema_names

    config = Config(api_key="k", root=tmp_path, read_only=True)
    result = tools.run(
        config,
        "web_search",
        json.dumps({"query": "python 3.13", "limit": "2", "categories": "it"}),
        approve=lambda *a, **kw: pytest.fail("web_search should not require approval"),
        started=lambda *a: None,
    )
    assert "What's New In Python 3.13" in result
    assert "https://docs.python.org/3.13/whatsnew/3.13.html" in result
    assert "Python Release 3.13.0" in result
    assert "Third result beyond limit" not in result
