import base64
import functools
import http.client
import json
import os
import tempfile
import threading
from http.server import BaseHTTPRequestHandler, SimpleHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import urlparse

import pytest

# Must be set before the app is imported so it uses a throwaway database.
os.environ["ZS_DATA_DIR"] = tempfile.mkdtemp(prefix="zenscrape-test-")
os.environ["ZS_FRONTEND_DIST"] = "/nonexistent"
os.environ["ZS_API_KEY"] = "local-test-api-key"
os.environ["ZS_ALLOW_LOCAL_URLS"] = "1"
# Fast tests: no politeness delay, one quick retry
os.environ["ZS_MIN_DELAY_MS"] = "0"
os.environ["ZS_RUN_RETRIES"] = "1"
os.environ["ZS_RETRY_BACKOFF_SECONDS"] = "0"
# "Test proxy" asks this host, which only our test proxy knows
os.environ["ZS_PROXY_CHECK_URL"] = "http://ipcheck.test/json"

from fastapi.testclient import TestClient  # noqa: E402

from app.main import app  # noqa: E402

SITE_DIR = Path(__file__).parent / "site"

CATALOG_PAGES = 3

MEMBERS_PAGE = b"""<!DOCTYPE html><html><head><title>Members</title></head>
<body><h1 class="welcome">Welcome back, member</h1></body></html>"""


class _TestSiteHandler(SimpleHTTPRequestHandler):
    """Static test pages plus a tiny fake login system:

    /members        members page if the `session=ok` cookie is set, else redirect to /login.html
    /set-session    sets the cookie (stands in for submitting a login form)
    /forbidden      answers 403 like a bot-protected site
    /visits         counts visits with a cookie (to check cookies are kept between runs)
    /catalog?page=N 3 pages of 3 products, linked with a "Next" link; past the end: 404
    /item/N         a product's detail page
    """

    def do_GET(self):
        path = urlparse(self.path).path
        if path == "/members":
            if "session=ok" in (self.headers.get("Cookie") or ""):
                return self._send(200, MEMBERS_PAGE)
            self.send_response(302)
            self.send_header("Location", "/login.html?next=/members")
            return self.end_headers()
        if path == "/set-session":
            self.send_response(302)
            self.send_header("Set-Cookie", "session=ok; Path=/")
            self.send_header("Location", "/members")
            return self.end_headers()
        if path == "/catalog":
            query = urlparse(self.path).query
            number = int(query.split("page=")[1]) if "page=" in query else 1
            if not 1 <= number <= CATALOG_PAGES:
                return self._send(404, b"<html><head><title>Not found</title></head><body>Not found</body></html>")
            items = "".join(
                f'<li class="product"><a class="name" href="/item/{n}">Product {n}</a>'
                f'<span class="price">${n},{n}00.50</span></li>'
                for n in range((number - 1) * 3 + 1, number * 3 + 1)
            )
            nxt = f'<a class="next" href="/catalog?page={number + 1}">Next</a>' if number < CATALOG_PAGES else ""
            return self._send(200, f"<html><head><title>Catalog {number}</title></head><body><ul>{items}</ul>{nxt}</body></html>".encode())
        if path.startswith("/item/"):
            n = path.rsplit("/", 1)[1]
            return self._send(
                200,
                f"<html><head><title>Product {n}</title></head><body><h1>Product {n}</h1>"
                f"<p class='sku'>SKU: ZS-{n}</p><p class='stock'>In stock ({int(n) * 10} available)</p></body></html>".encode(),
            )
        if path == "/visits":
            cookie = self.headers.get("Cookie") or ""
            visits = int(cookie.split("visits=")[1].split(";")[0]) + 1 if "visits=" in cookie else 1
            body = f"<html><body><p class='visits'>{visits}</p></body></html>".encode()
            self.send_response(200)
            self.send_header("Content-Type", "text/html")
            self.send_header("Set-Cookie", f"visits={visits}; Path=/; Max-Age=3600")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            return self.wfile.write(body)
        if path == "/forbidden":
            return self._send(403, b"<html><head><title>Forbidden</title></head><body>No</body></html>")
        return super().do_GET()

    def _send(self, status, body):
        self.send_response(status)
        self.send_header("Content-Type", "text/html; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, *args):
        pass


@pytest.fixture(scope="session")
def site_url():
    """A local web server serving the test pages."""
    handler = functools.partial(_TestSiteHandler, directory=SITE_DIR)
    server = ThreadingHTTPServer(("127.0.0.1", 0), handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    yield f"http://127.0.0.1:{server.server_port}"
    server.shutdown()


PROXY_USER, PROXY_PASS = "user", "secret"
FAKE_IPINFO = {"ip": "203.0.113.7", "city": "Berlin", "country": "DE", "org": "AS64500 Example Hosting GmbH", "timezone": "Europe/Berlin"}


class _TestProxyHandler(BaseHTTPRequestHandler):
    """A forwarding HTTP proxy that requires a password.

    It serves made-up hosts only it knows: shop.test (the test site) and
    ipcheck.test (a fake IP-info service), so a page loading proves that the
    browser really went through the proxy.
    """

    upstream_port = 0
    seen_hosts: list[str] = []

    def do_GET(self):
        expected = "Basic " + base64.b64encode(f"{PROXY_USER}:{PROXY_PASS}".encode()).decode()
        if self.headers.get("Proxy-Authorization") != expected:
            self.send_response(407)
            self.send_header("Proxy-Authenticate", 'Basic realm="test"')
            self.send_header("Content-Length", "0")
            return self.end_headers()
        url = urlparse(self.path)
        self.seen_hosts.append(url.hostname)
        if url.hostname == "ipcheck.test":
            return self._reply(200, {"Content-Type": "application/json"}, json.dumps(FAKE_IPINFO).encode())
        if url.hostname != "shop.test":
            return self._reply(502, {}, b"unknown host")
        conn = http.client.HTTPConnection("127.0.0.1", self.upstream_port)
        headers = {k: v for k, v in self.headers.items() if k.lower() not in ("proxy-authorization", "proxy-connection")}
        conn.request("GET", url.path + (f"?{url.query}" if url.query else ""), headers=headers)
        res = conn.getresponse()
        self._reply(res.status, dict(res.getheaders()), res.read())

    def _reply(self, status, headers, body):
        self.send_response(status)
        for k, v in headers.items():
            if k.lower() not in ("content-length", "transfer-encoding", "connection"):
                self.send_header(k, v)
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, *args):
        pass


@pytest.fixture(scope="session")
def proxy_server(site_url):
    """Address of the test proxy; it forwards http://shop.test/... to the test site."""
    _TestProxyHandler.upstream_port = urlparse(site_url).port
    server = ThreadingHTTPServer(("127.0.0.1", 0), _TestProxyHandler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    yield f"http://127.0.0.1:{server.server_port}"
    server.shutdown()


@pytest.fixture(scope="session")
def client():
    with TestClient(app, headers={"X-API-Key": os.environ["ZS_API_KEY"]}) as c:
        yield c
