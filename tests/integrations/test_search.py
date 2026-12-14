from unittest.mock import patch

import pytest
from ddgs.exceptions import TimeoutException

from faraday_harness import tools
from faraday_harness.integrations import search
from faraday_harness.integrations.ddgs import TEXT_BACKENDS


@pytest.fixture
def client(monkeypatch):
    monkeypatch.delenv("FARADAY_SEARCH_PROVIDER", raising=False)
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
