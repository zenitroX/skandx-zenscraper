"""Shared headless browser used for previews, extraction runs and live logins."""

import asyncio
import logging
import random
import time
from contextlib import asynccontextmanager
from dataclasses import dataclass, field
from pathlib import Path
from urllib.parse import urlparse

from playwright.async_api import Browser, BrowserContext, Error as PlaywrightError, Page, Playwright
from playwright.async_api import TimeoutError as PlaywrightTimeoutError
from playwright.async_api import async_playwright

from typing import Literal

from .config import (
    BROWSER_CHANNEL,
    IDLE_TIMEOUT_MS,
    LOCALE,
    MAX_BATCH_PAGES,
    MAX_INTERACTIVE_PAGES,
    MAX_PAGES,
    MIN_DELAY_MS,
    NAV_TIMEOUT_MS,
    TIMEZONE,
    USER_AGENT,
)

log = logging.getLogger(__name__)

VIEWPORT = {"width": 1366, "height": 900}
_STEALTH_JS = (Path(__file__).parent / "stealth.js").read_text()


class ScrapeError(Exception):
    """A page could not be loaded or extracted; the message is shown to the user.

    `site` carries the site analysis when the page did load (e.g. it was blocked).
    `retryable` says whether trying again later might succeed.
    """

    def __init__(self, message: str, site: dict | None = None, retryable: bool = False):
        super().__init__(message)
        self.site = site
        self.retryable = retryable


class LoginExpired(ScrapeError):
    """The saved login no longer works; the user has to log in again."""


@dataclass
class ProxyConfig:
    server: str  # e.g. http://host:port or socks5://host:port
    username: str | None = None
    password: str | None = None
    timezone: str | None = None
    locale: str | None = None

    def playwright(self) -> dict:
        cfg = {"server": self.server}
        if self.username:
            cfg["username"] = self.username
            cfg["password"] = self.password or ""
        return cfg


@dataclass
class PageLoad:
    requested_url: str
    final_url: str
    status: int | None
    headers: dict[str, str]
    redirects: list[str] = field(default_factory=list)
    load_ms: int = 0
    html_bytes: int | None = None
    raw_html: str | None = None


# Move the mouse a little and scroll down in uneven steps like a reader, so
# lazy-loaded content (images, infinite lists) renders; then back to the top.
_BROWSE_JS = """
async () => {
  const sleep = (ms) => new Promise((r) => setTimeout(r, ms));
  const rand = (a, b) => a + Math.random() * (b - a);
  for (let i = 0; i < 10; i++) {
    const before = window.scrollY;
    window.scrollBy(0, window.innerHeight * rand(0.6, 1.0));
    await sleep(rand(180, 420));
    if (window.scrollY === before) break;
  }
  window.scrollTo(0, 0);
}
"""


class _Pacer:
    """Keeps a polite, slightly random gap between page loads on the same site."""

    def __init__(self) -> None:
        self._next_allowed: dict[str, float] = {}
        self._lock = asyncio.Lock()

    async def wait(self, url: str) -> None:
        host = urlparse(url).hostname or ""
        async with self._lock:
            now = time.monotonic()
            start = max(now, self._next_allowed.get(host, 0.0))
            gap = MIN_DELAY_MS / 1000 * random.uniform(1.0, 2.0)
            self._next_allowed[host] = start + gap
        if start > now:
            await asyncio.sleep(start - now)


class BrowserManager:
    def __init__(self) -> None:
        self._playwright: Playwright | None = None
        self._browser: Browser | None = None
        self._interactive_slots = asyncio.Semaphore(MAX_INTERACTIVE_PAGES)
        self._batch_slots = asyncio.Semaphore(MAX_BATCH_PAGES)
        self._pacer = _Pacer()
        self.user_agent: str | None = None
        self.channel: str | None = None

    async def start(self) -> None:
        self._playwright = await async_playwright().start()
        for channel in dict.fromkeys([BROWSER_CHANNEL, "chromium"]):
            try:
                self._browser = await self._playwright.chromium.launch(
                    channel=channel,
                    args=["--disable-blink-features=AutomationControlled"],
                )
                self.channel = channel
                break
            except PlaywrightError as exc:
                log.warning("Browser channel %r unavailable (%s); trying the next one", channel, exc.message.splitlines()[0])
        if not self._browser:
            raise RuntimeError("No browser could be started; run `playwright install chromium`")
        # Look like the regular Chrome we really are, minus the "Headless" marker
        major = self._browser.version.split(".")[0]
        self.user_agent = USER_AGENT or (
            "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 "
            f"(KHTML, like Gecko) Chrome/{major}.0.0.0 Safari/537.36"
        )

    async def stop(self) -> None:
        if self._browser:
            await self._browser.close()
        if self._playwright:
            await self._playwright.stop()
        self._browser = self._playwright = None

    async def new_context(
        self,
        storage_state: dict | None = None,
        proxy: ProxyConfig | None = None,
        viewport=VIEWPORT,
    ) -> BrowserContext:
        if not self._browser:
            raise RuntimeError("Browser is not started")
        locale = (proxy and proxy.locale) or LOCALE
        context = await self._browser.new_context(
            user_agent=self.user_agent,
            viewport=viewport,
            locale=locale,
            # Match the time zone to the proxy's country when we know it
            timezone_id=(proxy and proxy.timezone) or TIMEZONE,
            storage_state=storage_state,
            proxy=proxy.playwright() if proxy else None,
        )
        languages = [locale, locale.split("-")[0]] if "-" in locale else [locale]
        await context.add_init_script(_STEALTH_JS.replace("__LANGUAGES__", repr(languages)))
        return context

    @asynccontextmanager
    async def page(
        self,
        storage_state: dict | None = None,
        proxy: ProxyConfig | None = None,
        priority: Literal["interactive", "batch"] = "interactive",
    ):
        """A fresh page in its own context (no shared cookies between jobs).

        `storage_state` restores cookies (a saved login or a previous run);
        `proxy` sends all traffic through that proxy.
        `priority` separates interactive preview/test sessions from batch background runs.
        """
        slots = self._batch_slots if priority == "batch" else self._interactive_slots
        async with slots:
            context = await self.new_context(storage_state, proxy)
            try:
                yield await context.new_page()
            finally:
                await context.close()

    async def open(self, page: Page, url: str) -> PageLoad:
        """Navigate and wait until the page has (mostly) finished rendering.

        HTTP errors don't raise here; callers decide using the site analysis.
        """
        await self._pacer.wait(url)
        started = time.monotonic()
        try:
            response = await page.goto(url, wait_until="domcontentloaded", timeout=NAV_TIMEOUT_MS)
        except PlaywrightTimeoutError:
            raise ScrapeError(f"Timed out loading {url}", retryable=True)
        except PlaywrightError as exc:
            message = exc.message.splitlines()[0]
            if "ERR_PROXY" in message or "ERR_TUNNEL" in message:
                raise ScrapeError(f"The proxy failed while loading {url}: {message}", retryable=True)
            raise ScrapeError(f"Could not load {url}: {message}", retryable=True)

        load = PageLoad(requested_url=url, final_url=page.url, status=None, headers={})
        if response:
            load.status = response.status
            load.headers = await response.all_headers()
            req = response.request.redirected_from
            while req:
                load.redirects.insert(0, req.url)
                req = req.redirected_from
            try:
                body = await response.body()
                load.html_bytes = len(body)
                load.raw_html = body.decode(errors="replace")
            except PlaywrightError:
                pass  # body unavailable (e.g. after a client-side redirect)

        try:
            await page.wait_for_load_state("networkidle", timeout=IDLE_TIMEOUT_MS)
        except PlaywrightTimeoutError:
            pass  # Sites with constant background traffic never go idle; that's fine.
        try:
            vw, vh = VIEWPORT["width"], VIEWPORT["height"]
            await page.mouse.move(random.uniform(0.2, 0.8) * vw, random.uniform(0.2, 0.6) * vh, steps=8)
            await page.evaluate(_BROWSE_JS)
        except PlaywrightError:
            pass  # the page navigated away meanwhile (client-side redirect)
        load.final_url = page.url
        load.load_ms = int((time.monotonic() - started) * 1000)
        return load


browser = BrowserManager()
