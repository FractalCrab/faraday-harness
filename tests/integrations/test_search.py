from unittest.mock import patch

import pytest
from ddgs.exceptions import DDGSException, TimeoutException

from faraday_harness import tools
from faraday_harness.integrations import search
from faraday_harness.integrations.ddgs import RETRY_PAUSE, TEXT_BACKENDS


@pytest.fixture
def client(monkeypatch):
    monkeypatch.delenv("FARADAY_SEARCH_PROVIDER", raising=False)
    monkeypatch.delenv("EXA_API_KEY", raising=False)
    with patch("faraday_harness.integrations.ddgs.DDGS") as factory:
        yield factory.return_value


def test_default_tool(client, tmp_path):
    client.text.return_value = [
        {"href": "/go/v1/AVY-wCN3", "title": "Hidden address"},
        {"href": "https://a.example", "title": "First", "body": "Some text"},
        {"href": "https://a.example", "title": "Duplicate"},
        {"href": "https://b.example"},
        {"href": "https://c.example"},
    ]
    output = tools.web_search(tmp_path, " python ", limit=2, time_range="month")
    client.text.assert_called_once_with(
        "python", backend=TEXT_BACKENDS, max_results=2, timelimit="m"
    )
    assert "brave" not in TEXT_BACKENDS and "/go/" not in output
    assert "First" in output and "Some text" in output and "b.example" in output
    assert "Duplicate" not in output and "c.example" not in output


def test_only_unusable_links_is_an_error(client, tmp_path):
    client.text.return_value = [{"href": "/go/v1/AVY-wCN3", "title": "Hidden address"}]
    with pytest.raises(ValueError, match="no usable links"):
        tools.web_search(tmp_path, "python")


NO_RESULTS = DDGSException("No results found.")  # what DDGS also says when engines block it


@pytest.fixture
def pauses(monkeypatch):
    waited = []
    monkeypatch.setattr("faraday_harness.integrations.ddgs.time.sleep", waited.append)
    return waited


def test_empty_search_is_retried_once_after_a_pause(client, pauses, tmp_path):
    client.text.side_effect = [NO_RESULTS, [{"href": "https://a.example", "title": "Found"}]]
    assert "Found" in tools.web_search(tmp_path, "python")
    assert client.text.call_count == 2
    assert pauses == [RETRY_PAUSE]


def test_empty_search_says_engines_may_be_blocking(client, pauses, tmp_path):
    client.text.side_effect = NO_RESULTS
    with pytest.raises(ValueError, match="may be blocking"):
        tools.web_search(tmp_path, "python")
    assert client.text.call_count == 2


def test_other_search_failures_are_not_retried(client, pauses, tmp_path):
    client.text.side_effect = TimeoutException("timeout")
    with pytest.raises(ValueError, match="timeout"):
        tools.web_search(tmp_path, "python")
    assert client.text.call_count == 1
    assert pauses == []


def test_default_cli(client, capsys):
    client.news.return_value = [{"url": "https://example.org", "date": "2026-01-01"}]
    assert search.main(["python", "-c", "news", "-t", "day"]) == 0
    client.news.assert_called_once_with("python", max_results=8, timelimit="d")
    assert "2026-01-01" in capsys.readouterr().out


def test_override(client, monkeypatch, capsys):
    monkeypatch.setenv("FARADAY_SEARCH_PROVIDER", "searxng")
    client.text.side_effect = TimeoutException("timeout")
    assert search.main(["--provider", "ddgs", "python"]) == 1
    assert "timeout" in capsys.readouterr().err


@pytest.mark.parametrize(
    "args",
    [["-c", "it"], ["--language", "en"], ["--provider", "ddgs", "--url", "http://localhost"]],
)
def test_unsupported_options(client, args):
    assert search.main(["python", *args]) == 1
    client.text.assert_not_called()
