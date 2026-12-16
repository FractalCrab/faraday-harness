"""Tests for the Exa search provider. No key and no network are used."""

import io
import json
import urllib.error

import pytest

from faraday_harness import tools
from faraday_harness.integrations import exa, search

KEY = "exa-secret"
SAMPLE = {
    "requestId": "r1",
    "results": [
        {
            "title": "Create an  app",
            "url": "https://docs.streamlit.io/create",
            "publishedDate": "2026-10-03T00:00:00.000Z",
            "highlights": ["Run   streamlit", "Then edit app.py"],
        },
        {"title": "Duplicate", "url": "https://docs.streamlit.io/create"},
        {"title": "", "url": "https://b.example"},
    ],
}


@pytest.fixture
def api(monkeypatch):
    """Record requests. Set api.reply to a payload or an exception."""

    class Api:
        def __init__(self):
            self.reply = SAMPLE
            self.requests = []

        def open(self, request, timeout):
            self.requests.append(request)
            if isinstance(self.reply, Exception):
                raise self.reply
            return io.BytesIO(json.dumps(self.reply).encode())

        @property
        def body(self):
            return json.loads(self.requests[-1].data)

    fake = Api()
    monkeypatch.setattr(exa.urllib.request, "urlopen", fake.open)
    monkeypatch.setenv("EXA_API_KEY", KEY)
    monkeypatch.delenv("FARADAY_SEARCH_PROVIDER", raising=False)
    return fake


def http_error(code, message="details"):
    body = io.BytesIO(json.dumps({"error": message, "tag": "T"}).encode())
    return urllib.error.HTTPError("https://api.exa.ai/search", code, "x", {}, body)


def test_key_makes_exa_the_default(api, tmp_path):
    output = tools.web_search(tmp_path, " streamlit app ", limit=5)
    request = api.requests[0]
    assert request.full_url == "https://api.exa.ai/search"
    assert request.get_method() == "POST"
    assert request.get_header("X-api-key") == KEY
    assert api.body == {
        "query": "streamlit app",
        "type": "lite",
        "numResults": 5,
        "contents": {"highlights": {"maxCharacters": exa.SNIPPET_CHARS}},
    }
    assert "1. Create an app [2026-10-03]" in output
    assert "Run streamlit ... Then edit app.py" in output
    assert "2. https://b.example" in output
    assert "Duplicate" not in output


def test_news_and_time_range(api, tmp_path):
    tools.web_search(tmp_path, "python", categories="news", time_range="day")
    assert api.body["category"] == "news"
    assert api.body["startPublishedDate"].endswith("Z")


def test_no_matches_is_not_an_error(api, tmp_path):
    api.reply = {"results": []}
    assert "No results found" in tools.web_search(tmp_path, "python")


@pytest.mark.parametrize(
    ("reply", "expected"),
    [
        (http_error(401), "EXA_API_KEY was rejected"),
        (http_error(402), "out of credits"),
        (http_error(429), "busy"),
        (http_error(503), "busy"),
        (http_error(400, "bad query"), "HTTP 400: bad query"),
        (urllib.error.URLError("offline"), "offline"),
        ({"unexpected": True}, "unexpected reply"),
    ],
)
def test_failures_are_explained_without_the_key(api, capsys, reply, expected):
    api.reply = reply
    assert search.main(["python"]) == 1
    error = capsys.readouterr().err
    assert expected in error
    assert KEY not in error


def test_exa_needs_a_key(api, monkeypatch, capsys):
    monkeypatch.delenv("EXA_API_KEY")
    assert search.main(["--provider", "exa", "python"]) == 1
    assert "EXA_API_KEY is not set" in capsys.readouterr().err
    assert api.requests == []


@pytest.mark.parametrize("args", [["-c", "it"], ["-l", "en"], ["--provider", "exa", "-e", "bing"]])
def test_unsupported_options(api, args):
    assert search.main(["python", *args]) == 1
    assert api.requests == []


def test_chosen_provider_wins_over_the_key(api, monkeypatch):
    monkeypatch.setenv("FARADAY_SEARCH_PROVIDER", "ddgs")
    monkeypatch.setattr(
        "faraday_harness.integrations.ddgs.search_web", lambda query, **options: "from ddgs"
    )
    assert search.search_web("python") == "from ddgs"
    assert api.requests == []
