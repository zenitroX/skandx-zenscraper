"""Live, interactive browser sessions shown in the panel, used to log in to sites.

The page is rendered by our browser; its screen is streamed to the panel as
JPEG frames (Chrome DevTools screencast) and the user's mouse and keyboard
input is replayed on it. The user handles passwords, 2FA and CAPTCHAs
themselves, and we only keep the resulting cookies.
"""

import asyncio
import base64
import logging
import time
import uuid

from playwright.async_api import BrowserContext, CDPSession, Error as PlaywrightError, Page

from .browser import ProxyConfig, browser
from .config import LOGIN_SESSION_IDLE_SECONDS, MAX_LOGIN_SESSIONS

log = logging.getLogger(__name__)

LIVE_VIEWPORT = {"width": 1280, "height": 800}
_BUTTONS = {"left", "middle", "right"}


class LiveSession:
    def __init__(self, profile_id: int, context: BrowserContext):
        self.id = uuid.uuid4().hex
        self.profile_id = profile_id
        self.context = context
        self.page: Page | None = None
        self._cdp: CDPSession | None = None
        self._frame: bytes | None = None
        self._events: list[dict] = []
        self._wake = asyncio.Event()
        self.last_activity = time.monotonic()
        self.closed = False

    # ---------- page and screencast ----------

    async def start(self, url: str) -> None:
        self.context.on("page", lambda p: asyncio.create_task(self._switch_to(p)))
        page = await self.context.new_page()
        await self._switch_to(page)
        self._navigate(url)

    async def _switch_to(self, page: Page) -> None:
        """Show this page (also used when a site opens a popup, e.g. "Sign in with Google")."""
        if self.closed or page is self.page:
            return
        self.page = page
        page.on("framenavigated", lambda f: f == page.main_frame and self._on_navigated(page))
        page.on("close", lambda _: asyncio.create_task(self._page_closed(page)))
        await self._start_screencast(page)
        self._emit({"type": "nav", "url": page.url})

    def _on_navigated(self, page: Page) -> None:
        self._emit({"type": "nav", "url": page.url})
        # Chrome may move the tab to a new renderer process when it navigates to
        # another site, which silently ends the screencast; start it again.
        asyncio.create_task(self._start_screencast(page))

    async def _start_screencast(self, page: Page) -> None:
        if self.closed or page is not self.page:
            return
        old, self._cdp = self._cdp, None
        if old:
            try:
                await old.detach()
            except PlaywrightError:
                pass
        try:
            cdp = await self.context.new_cdp_session(page)
            cdp.on("Page.screencastFrame", lambda params: self._on_frame(cdp, params))
            await cdp.send(
                "Page.startScreencast",
                {"format": "jpeg", "quality": 70, "maxWidth": LIVE_VIEWPORT["width"], "maxHeight": LIVE_VIEWPORT["height"]},
            )
            self._cdp = cdp
        except PlaywrightError as exc:
            # The page navigated again mid-setup; that navigation restarts it.
            log.debug("screencast restart skipped: %s", exc)

    async def _page_closed(self, page: Page) -> None:
        if page is self.page and not self.closed:
            self.page = None
            remaining = [p for p in self.context.pages if not p.is_closed()]
            if remaining:
                await self._switch_to(remaining[-1])

    def _on_frame(self, cdp: CDPSession, params: dict) -> None:
        self._frame = base64.b64decode(params["data"])
        self._wake.set()
        asyncio.create_task(self._ack(cdp, params["sessionId"]))

    async def _ack(self, cdp: CDPSession, frame_session: int) -> None:
        try:
            await cdp.send("Page.screencastFrameAck", {"sessionId": frame_session})
        except PlaywrightError:
            pass  # page closed meanwhile

    def _emit(self, event: dict) -> None:
        self._events.append(event)
        self._wake.set()

    async def next_output(self) -> tuple[list[dict], bytes | None]:
        """Wait for new events and/or a new frame to send to the panel."""
        await self._wake.wait()
        self._wake.clear()
        events, self._events = self._events, []
        frame, self._frame = self._frame, None
        return events, frame

    # ---------- user input ----------

    def _navigate(self, url: str) -> None:
        async def go():
            try:
                await self.page.goto(url, wait_until="domcontentloaded")
            except PlaywrightError as exc:
                self._emit({"type": "error", "message": exc.message.splitlines()[0]})

        asyncio.create_task(go())

    async def handle(self, msg: dict) -> None:
        self.last_activity = time.monotonic()
        page = self.page
        if page is None or page.is_closed():
            return
        kind = msg.get("type")
        try:
            if kind == "mouse":
                x, y = float(msg["x"]), float(msg["y"])
                button = msg.get("button") if msg.get("button") in _BUTTONS else "left"
                await page.mouse.move(x, y)
                if msg.get("action") == "down":
                    await page.mouse.down(button=button)
                elif msg.get("action") == "up":
                    await page.mouse.up(button=button)
            elif kind == "wheel":
                await page.mouse.move(float(msg["x"]), float(msg["y"]))
                await page.mouse.wheel(float(msg.get("dx", 0)), float(msg.get("dy", 0)))
            elif kind == "key":
                key = str(msg["key"])
                if msg.get("action") == "up":
                    await page.keyboard.up(key)
                else:
                    await page.keyboard.down(key)
            elif kind == "text":
                await page.keyboard.insert_text(str(msg["text"]))
            elif kind == "navigate":
                url = str(msg["url"]).strip()
                self._navigate(url if "://" in url else f"https://{url}")
            elif kind == "back":
                asyncio.create_task(page.go_back())
            elif kind == "reload":
                asyncio.create_task(page.reload())
        except (PlaywrightError, KeyError, ValueError) as exc:
            # e.g. a key name the browser doesn't know; ignore and keep going
            log.debug("live input ignored: %s", exc)

    async def storage_state(self) -> dict:
        return await self.context.storage_state()

    async def close(self) -> None:
        if self.closed:
            return
        self.closed = True
        self._emit({"type": "closed"})
        try:
            await self.context.close()
        except PlaywrightError:
            pass


class LiveSessions:
    def __init__(self) -> None:
        self._sessions: dict[str, LiveSession] = {}

    async def create(
        self, profile_id: int, url: str, storage_state: dict | None, proxy: ProxyConfig | None = None
    ) -> LiveSession:
        await self._reap()
        if len(self._sessions) >= MAX_LOGIN_SESSIONS:
            raise RuntimeError(
                f"Too many open login browsers (max {MAX_LOGIN_SESSIONS}). Close one and try again."
            )
        context = await browser.new_context(storage_state, proxy, viewport=LIVE_VIEWPORT)
        session = LiveSession(profile_id, context)
        self._sessions[session.id] = session
        await session.start(url)
        return session

    def get(self, session_id: str) -> LiveSession | None:
        return self._sessions.get(session_id)

    async def close(self, session_id: str) -> None:
        session = self._sessions.pop(session_id, None)
        if session:
            await session.close()

    async def close_all(self) -> None:
        for sid in list(self._sessions):
            await self.close(sid)

    async def _reap(self) -> None:
        cutoff = time.monotonic() - LOGIN_SESSION_IDLE_SECONDS
        for sid, session in list(self._sessions.items()):
            if session.last_activity < cutoff:
                await self.close(sid)

    async def reap_forever(self) -> None:
        while True:
            await asyncio.sleep(30)
            await self._reap()


live_sessions = LiveSessions()
