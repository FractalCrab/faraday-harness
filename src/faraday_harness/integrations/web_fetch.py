"""Read public web pages without sending credentials or following unchecked redirects."""

import http.client
import ipaddress
import re
import socket
import ssl
from urllib.parse import quote, urljoin, urlsplit

MAX_BYTES = 2_000_000
TIMEOUT = 12
REDIRECTS = {301, 302, 303, 307, 308}


def _addresses(host, port):
    addresses = []
    for *_, sockaddr in socket.getaddrinfo(host, port, type=socket.SOCK_STREAM):
        ip = ipaddress.ip_address(sockaddr[0])
        if (
            not ip.is_global
            or ip.is_multicast
            or ip.is_reserved
            or (ip.version == 6 and (ip.ipv4_mapped or ip.sixtofour or ip.teredo))
        ):
            raise ValueError("web_fetch requires a public address.")
        if str(ip) not in addresses:
            addresses.append(str(ip))
    return addresses


def _connect(host, port, secure):
    # Pin the connection to a validated numeric address. Preserve hostname for TLS and Host.
    addresses = _addresses(host, port)
    for address in addresses:
        try:
            sock = socket.create_connection((address, port), timeout=TIMEOUT)
        except OSError:
            if address == addresses[-1]:
                raise
            continue
        conn = http.client.HTTPConnection(host, port, timeout=TIMEOUT)
        if secure:
            try:
                sock = ssl.create_default_context().wrap_socket(sock, server_hostname=host)
            except Exception:
                sock.close()
                raise
        conn.sock = sock
        return conn
    raise ValueError("No address found.")


def _download(url):
    for _ in range(6):
        parsed = urlsplit(url)
        if (
            parsed.scheme not in ("https", "http")
            or not parsed.hostname
            or parsed.username is not None
        ):
            raise ValueError("Use a public HTTP(S) URL without credentials.")
        secure = parsed.scheme == "https"
        port = 443 if secure else 80
        if parsed.port not in (None, port) or "%" in parsed.hostname:
            raise ValueError("Only standard HTTP and HTTPS ports and unscoped hosts are supported.")
        host = parsed.hostname.encode("idna").decode("ascii")
        target = quote(parsed.path or "/", safe="/%:@!$&'()*+,;=-._~")
        if parsed.query:
            target += "?" + quote(parsed.query, safe="/?%:@!$&'()*+,;=-._~")
        conn = _connect(host, port, secure)
        try:
            authority = f"[{host}]" if ":" in host else host
            conn.request("GET", target, headers={"Host": authority, "User-Agent": "Faraday/1.0"})
            with conn.getresponse() as response:
                if response.status in REDIRECTS and response.getheader("Location"):
                    url = urljoin(url, response.getheader("Location"))
                    continue
                if response.status in (404, 410):
                    raise ValueError(
                        f"HTTP {response.status}: Page unavailable. "
                        "Use web_search to find a current URL instead of retrying this one."
                    )
                if response.status != 200:
                    raise ValueError(f"HTTP {response.status} fetching page.")
                mime = response.headers.get_content_type()
                if mime not in {
                    "text/html",
                    "application/xhtml+xml",
                    "text/plain",
                    "text/markdown",
                }:
                    raise ValueError(f"Unsupported page type: {mime}")
                if response.getheader("Content-Encoding", "identity") != "identity":
                    raise ValueError("Unsupported response encoding.")
                data = response.read(MAX_BYTES + 1)
                if len(data) > MAX_BYTES:
                    raise ValueError("Page exceeds 2 MB.")
                charset = response.headers.get_content_charset() or "utf-8"
                return url, mime, data.decode(charset, errors="replace")
        finally:
            conn.close()
    raise ValueError("Too many redirects.")


def _markdown(html, url):
    from bs4 import BeautifulSoup
    from markdownify import MarkdownConverter

    soup = BeautifulSoup(html, "html.parser")
    for tag in soup.select(
        "script, style, noscript, nav, footer, aside, form, svg, iframe, "
        "template, [hidden], .ad, .ads, .advertisement, .headerlink, [role=navigation]"
    ):
        tag.decompose()
    main = soup.select_one("main, article, [role=main]") or soup.body or soup
    for link in main.select("a[href]"):
        href = urljoin(url, link["href"])
        if urlsplit(href).scheme in {"http", "https"}:
            link["href"] = href
        else:
            link.unwrap()
    return MarkdownConverter(heading_style="ATX", strip=["img"]).convert_soup(main).strip()


def _section(text, section):
    headings = list(re.finditer(r"^(#{1,6})[ \t]+(.+)$", text, re.MULTILINE))
    key = section.strip().casefold()
    for index, heading in enumerate(headings):
        if key in heading[2].casefold():
            for following in headings[index + 1 :]:
                if len(following[1]) <= len(heading[1]):
                    return text[heading.start() : following.start()].strip()
            return text[heading.start() :]
    choices = ", ".join(h[2] for h in headings[:20])
    raise ValueError(f"Section not found. Available headings: {choices[:800] or 'none'}")


def fetch_page(url: str, section: str = "", max_chars: int = 6000) -> str:
    url, mime, text = _download(url.strip())
    if mime in {"text/html", "application/xhtml+xml"}:
        text = _markdown(text, url)
    if section.strip():
        text = _section(text, section)
    if not text.strip():
        raise ValueError("No readable text found.")
    limit = max(1, min(max_chars, 12000))
    if len(text) > limit:
        text = text[:limit] + "\n[Truncated. Request a specific section by heading.]"
    return f"Source: {url} (untrusted web content)\n{text}"
