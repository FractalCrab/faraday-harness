from email.message import Message
from unittest.mock import MagicMock

import pytest

from faraday_harness import tools
from faraday_harness.integrations import web_fetch as reader

URL = "https://example.org/docs/page"


def response(status=200, mime="text/html", body=b"ok"):
    conn = MagicMock()
    page = conn.getresponse.return_value.__enter__.return_value
    page.status = status
    page.headers = Message()
    page.headers["Content-Type"] = mime
    page.getheader.side_effect = page.headers.get
    page.read.return_value = body
    return conn, page


def test_read_section(tmp_path, monkeypatch):
    conn, _ = response(
        body=b"""<main><h1>Overview</h1><h2>New features</h2>
    <nav>menu</nav><script>hidden</script><div class="ad">ad text</div>
    <h3>Nested</h3><a href="next">Link</a><h2>Later</h2></main>"""
    )
    monkeypatch.setattr(reader, "_connect", lambda *_: conn)
    output = tools.web_fetch(tmp_path, URL, section="FEATURES")
    assert "## New features" in output and "### Nested" in output
    assert "[Link](https://example.org/docs/next)" in output
    assert not any(word in output for word in ("menu", "hidden", "ad text", "Later", "Overview"))
    conn.close.assert_called_once()


@pytest.mark.parametrize(
    "url", ["file:///etc/hosts", "http://a:b@example.org", "https://example.org:8080"]
)
def test_invalid_url(url):
    with pytest.raises(ValueError):
        reader.fetch_page(url)


@pytest.mark.parametrize(
    "address", ["127.0.0.1", "10.0.0.1", "169.254.169.254", "::1", "::ffff:127.0.0.1", "fd00::1"]
)
def test_redirect_rechecks_dns(monkeypatch, address):
    conn, page = response(302)
    page.headers["Location"] = "http://other.example/"
    lookup = MagicMock(side_effect=[[(("1.1.1.1", 80),)], [((address, 80),)]])
    dial = MagicMock()
    monkeypatch.setattr(reader.socket, "getaddrinfo", lookup)
    monkeypatch.setattr(reader.socket, "create_connection", dial)
    monkeypatch.setattr(reader.http.client, "HTTPConnection", lambda *a, **kw: conn)
    with pytest.raises(ValueError, match="public address"):
        reader.fetch_page("http://example.org/")
    dial.assert_called_once_with(("1.1.1.1", 80), timeout=reader.TIMEOUT)


def test_size_and_type(monkeypatch):
    conn, page = response(mime="text/plain", body=b"hello world")
    monkeypatch.setattr(reader, "_connect", lambda *_: conn)
    assert "hello\n[Truncated" in reader.fetch_page(URL, max_chars=5)
    page.read.return_value = b"x" * (reader.MAX_BYTES + 1)
    with pytest.raises(ValueError, match="2 MB"):
        reader.fetch_page(URL)
    page.headers.replace_header("Content-Type", "application/octet-stream")
    with pytest.raises(ValueError, match="Unsupported page"):
        reader.fetch_page(URL)


@pytest.mark.parametrize("status", [404, 410])
def test_missing_page_suggests_search(monkeypatch, status):
    conn, page = response(status)
    monkeypatch.setattr(reader, "_connect", lambda *_: conn)
    with pytest.raises(ValueError, match=f"HTTP {status}.*web_search"):
        reader.fetch_page(URL, max_chars=2000)
    page.read.assert_not_called()
