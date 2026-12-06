"""
Abstract base scraper module providing Playwright browser management,
anti-bot stealth headers, polite rate-limiting, and async PDF download helpers.
"""

import asyncio
import hashlib
import ipaddress
import logging
import random
import socket
from abc import ABC, abstractmethod
from pathlib import Path
from typing import Any, AsyncGenerator, Dict, List, Optional
from urllib.parse import urljoin, urlparse
import httpx
from tenacity import retry, retry_if_exception, stop_after_attempt, wait_exponential

from config.settings import get_settings

logger = logging.getLogger("auction_engine.scrapers.base")

MAX_PDF_BYTES = 25 * 1024 * 1024
MAX_IMAGE_BYTES = 10 * 1024 * 1024
MAX_REDIRECTS = 3


def _is_blocked_ip(ip_str: str) -> bool:
    ip_obj = ipaddress.ip_address(ip_str)
    return (
        ip_obj.is_private
        or ip_obj.is_loopback
        or ip_obj.is_link_local
        or ip_obj.is_multicast
        or ip_obj.is_reserved
        or ip_obj.is_unspecified
    )


def validate_public_http_url(url: str) -> str:
    """Ensure URL is http(s) and does not resolve to private/loopback/link-local IPs (SSRF guard)."""
    parsed = urlparse(url)
    if parsed.scheme not in ("http", "https") or not parsed.hostname:
        raise ValueError(f"Invalid HTTP(S) URL: {url}")
    host = parsed.hostname
    try:
        if _is_blocked_ip(host):
            raise ValueError(f"Blocked non-public IP address: {host}")
        return url
    except ValueError as exc:
        if "Blocked non-public" in str(exc):
            raise
    infos = socket.getaddrinfo(host, None)
    if not infos:
        raise ValueError(f"Could not resolve host: {host}")
    for info in infos:
        ip_str = info[4][0].split("%")[0]
        if _is_blocked_ip(ip_str):
            raise ValueError(f"Host {host} resolves to blocked non-public IP {ip_str}")
    return url


def _verify_stream_peer_ip(response: httpx.Response) -> None:
    """Close TOCTOU DNS-rebinding gap by checking the connected peer IP before reading bytes."""
    net_stream = response.extensions.get("network_stream")
    if net_stream is None:
        return
    server_addr = net_stream.get_extra_info("server_addr")
    if server_addr and isinstance(server_addr, (tuple, list)) and server_addr[0]:
        peer_ip = str(server_addr[0]).split("%")[0]
        if _is_blocked_ip(peer_ip):
            raise ValueError(f"Blocked connection to non-public peer IP {peer_ip}")


def safe_download_bytes_sync(client: httpx.Client, url: str, max_bytes: int = MAX_IMAGE_BYTES) -> Optional[bytes]:
    """Stream HTTP(S) bytes synchronously with SSRF redirect + peer-IP validation and a hard size cap."""
    current_url = validate_public_http_url(url)
    for _ in range(MAX_REDIRECTS + 1):
        with client.stream("GET", current_url, follow_redirects=False) as resp:
            _verify_stream_peer_ip(resp)
            if resp.is_redirect and resp.headers.get("location"):
                current_url = validate_public_http_url(urljoin(current_url, resp.headers["location"]))
                continue
            if resp.status_code != 200:
                return None
            cl = resp.headers.get("content-length")
            if cl and cl.isdigit() and int(cl) > max_bytes:
                raise ValueError(f"Response exceeds {max_bytes} byte limit ({cl} bytes)")
            buf = bytearray()
            for chunk in resp.iter_bytes():
                buf.extend(chunk)
                if len(buf) > max_bytes:
                    raise ValueError(f"Response exceeded {max_bytes} byte limit")
            return bytes(buf)
    return None

# Realistic Linux Chrome headers aligned with stealth.js WebGL profile
DEFAULT_HEADERS = {
    "User-Agent": (
        "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 "
        "(KHTML, like Gecko) Chrome/124.0.0.0 Safari/537.36"
    ),
    "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,image/avif,image/webp,*/*;q=0.8",
    "Accept-Language": "en-US,en;q=0.9,ta;q=0.8",
    "Sec-Ch-Ua": '"Not-A.Brand";v="99", "Chromium";v="124", "Google Chrome";v="124"',
    "Sec-Ch-Ua-Mobile": "?0",
    "Sec-Ch-Ua-Platform": '"Linux"',
    "Sec-Fetch-Dest": "document",
    "Sec-Fetch-Mode": "navigate",
    "Sec-Fetch-Site": "none",
    "Sec-Fetch-User": "?1",
    "Upgrade-Insecure-Requests": "1",
}


def _is_retryable_download_error(exc: BaseException) -> bool:
    """Retry network errors and 5xx HTTP responses, but fail fast on 4xx client errors."""
    if isinstance(exc, httpx.RequestError):
        return True
    if isinstance(exc, httpx.HTTPStatusError):
        return exc.response.status_code >= 500
    return False


class BaseScraper(ABC):
    """Abstract base scraper with Playwright browser session and HTTP download capabilities."""

    def __init__(self, headless: Optional[bool] = None, tmp_dir: Optional[str] = None):
        settings = get_settings()
        self.headless = headless if headless is not None else settings.playwright_headless
        self.tmp_dir = Path(tmp_dir or settings.tmp_download_dir)
        self.tmp_dir.mkdir(parents=True, exist_ok=True)
        self.playwright = None
        self.browser = None
        self._http_client: Optional[httpx.AsyncClient] = None

    async def get_http_client(self) -> httpx.AsyncClient:
        """Retrieve or create persistent async HTTP client with browser headers."""
        if self._http_client is None or self._http_client.is_closed:
            self._http_client = httpx.AsyncClient(
                headers=DEFAULT_HEADERS,
                follow_redirects=False,
                timeout=30.0,
            )
        return self._http_client

    async def start(self):
        """Initialize Playwright browser session."""
        try:
            from playwright.async_api import async_playwright

            self.playwright = await async_playwright().start()
            self.browser = await self.playwright.chromium.launch(
                headless=self.headless,
                args=[
                    "--no-sandbox",
                    "--disable-setuid-sandbox",
                    "--disable-blink-features=AutomationControlled",
                    "--disable-infobars",
                    "--disable-dev-shm-usage",
                    "--disable-gpu",
                    "--disable-background-networking",
                ],
            )
            logger.info("Playwright Chromium browser launched (headless=%s)", self.headless)
        except Exception as e:
            logger.error("Failed to launch Playwright browser: %s", e)
            raise e

    async def new_page(self):
        """Create a new browser context and page configured with realistic stealth viewport and headers."""
        if not self.browser:
            await self.start()

        context = await self.browser.new_context(
            viewport={"width": 1920, "height": 1080},
            user_agent=DEFAULT_HEADERS["User-Agent"],
            locale="en-US",
            timezone_id="Asia/Kolkata",
        )
        page = await context.new_page()
        # Only set safe non-navigation headers so XHR/Fetch Sec-Fetch-* headers are not corrupted
        await page.set_extra_http_headers({"Accept-Language": DEFAULT_HEADERS["Accept-Language"]})
        stealth_path = Path(__file__).resolve().parent / "stealth.js"
        if stealth_path.exists():
            stealth_js = stealth_path.read_text(encoding="utf-8").replace("__LANGUAGES__", '["en-US", "en", "ta"]')
            await page.add_init_script(stealth_js)
        return page

    async def polite_sleep(self, min_seconds: float = 1.5, max_seconds: float = 3.5):
        """Introduce randomized delay between scraper interactions to emulate human traffic."""
        delay = random.uniform(min_seconds, max_seconds)
        await asyncio.sleep(delay)

    async def goto_checked(self, page: Any, url: str, portal_key: str, **goto_kwargs):
        """Navigate with Playwright and raise PortalAccessError if blocked or behind a login wall."""
        from scrapers.site_guard import PortalAccessError, inspect_page_access

        response = await page.goto(url, **goto_kwargs)
        access = await inspect_page_access(page, response, requested_url=url)
        if access["verdict"] in ("blocked", "login_required"):
            raise PortalAccessError(
                portal_key=portal_key,
                status=access["verdict"],
                reason=access["reason"] or f"Access {access['verdict']}",
                http_status=access["status"],
                protection=access["protection"],
            )
        return response, access

    @retry(
        stop=stop_after_attempt(3),
        wait=wait_exponential(multiplier=1.5, min=2, max=10),
        retry=retry_if_exception(_is_retryable_download_error),
        reraise=True,
    )
    async def download_file(self, url: str, source_tag: str, max_bytes: int = MAX_PDF_BYTES) -> Optional[Path]:
        """
        Stream-download a PDF or notice image into ./tmp_notices/{source}_{hash}.{ext}
        with SSRF IP/redirect validation, hard byte cap, and PDF magic-byte check.
        """
        if not url or not url.startswith("http"):
            logger.warning("Invalid URL for download: %s", url)
            return None

        try:
            current_url = validate_public_http_url(url)
        except ValueError as exc:
            logger.warning("Blocked download URL %s: %s", url, exc)
            return None

        parsed_url = urlparse(url)
        url_hash = hashlib.sha256(url.encode("utf-8")).hexdigest()[:16]
        file_ext = Path(parsed_url.path).suffix.lower() or ".pdf"
        dest_filename = f"{source_tag}_{url_hash}{file_ext}"
        dest_path = self.tmp_dir / dest_filename

        client = await self.get_http_client()
        logger.info("Downloading notice from %s to %s", url, dest_path.name)

        buf = bytearray()
        content_type = ""
        for _ in range(MAX_REDIRECTS + 1):
            async with client.stream("GET", current_url, follow_redirects=False) as response:
                try:
                    _verify_stream_peer_ip(response)
                except ValueError as exc:
                    logger.warning("Blocked peer IP for %s: %s", current_url, exc)
                    return None
                if response.is_redirect and response.headers.get("location"):
                    try:
                        current_url = validate_public_http_url(urljoin(current_url, response.headers["location"]))
                    except ValueError as exc:
                        logger.warning("Blocked redirect from %s: %s", url, exc)
                        return None
                    continue
                response.raise_for_status()
                content_type = response.headers.get("content-type", "").lower()
                cl = response.headers.get("content-length")
                if cl and cl.isdigit() and int(cl) > max_bytes:
                    logger.warning("Skipping oversized file from %s (%s > %d bytes)", url, cl, max_bytes)
                    return None
                async for chunk in response.aiter_bytes():
                    buf.extend(chunk)
                    if len(buf) > max_bytes:
                        logger.warning("Aborted oversized download from %s (> %d bytes)", url, max_bytes)
                        return None
                break
        else:
            logger.warning("Too many redirects downloading %s", url)
            return None

        content = bytes(buf)
        is_pdf = (
            file_ext == ".pdf"
            or "application/pdf" in content_type
            or "pdf" in parsed_url.query.lower()
        )
        if is_pdf and not content.lstrip().startswith(b"%PDF-"):
            logger.warning("Downloaded content from %s is not a valid PDF; skipping.", url)
            return None

        dest_path.write_bytes(content)
        logger.info("Successfully downloaded %d bytes to %s", len(content), dest_path.name)
        return dest_path

    async def close(self):
        """Teardown browser session and HTTP clients."""
        if self._http_client and not self._http_client.is_closed:
            await self._http_client.aclose()
        if self.browser:
            await self.browser.close()
        if self.playwright:
            await self.playwright.stop()
        logger.info("BaseScraper resources released.")

    async def __aenter__(self):
        await self.start()
        return self

    async def __aexit__(self, exc_type, exc_val, exc_tb):
        await self.close()

    @abstractmethod
    async def scrape(self) -> AsyncGenerator[Dict[str, Any], None]:
        """Abstract generator yielding scraped notice items with metadata and PDF file paths."""
        pass

