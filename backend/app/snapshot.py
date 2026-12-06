"""Render a target page and store a static copy that the control panel can show.

Most sites refuse to be embedded in an iframe, so instead of framing the live
site we load it in our own browser, strip everything executable, and serve that
copy with the click-to-select picker injected.
"""

import asyncio
import re
import secrets
import time
import uuid
from dataclasses import dataclass
from pathlib import Path

from playwright.async_api import Error as PlaywrightError

from . import siteinfo
from .browser import ProxyConfig, ScrapeError, browser
from .config import SNAPSHOT_DIR, SNAPSHOT_TTL_SECONDS

PICKER_JS = (Path(__file__).parent / "picker.js").read_text()

# Runs inside the rendered page. Removes scripts and event handlers but keeps
# the element structure intact, so selectors chosen on the copy also work on
# the live site (removing <script> tags doesn't shift :nth-of-type for others).
_SANITIZE_JS = """
() => {
  document
    .querySelectorAll('script, noscript, iframe, object, embed, base, meta[http-equiv]')
    .forEach((el) => el.remove());
  for (const el of document.querySelectorAll('*')) {
    for (const { name, value } of [...el.attributes]) {
      if (name.startsWith('on') || /^\\s*javascript:/i.test(value)) el.removeAttribute(name);
    }
  }
  // Pin down responsive and lazy images to what actually loaded.
  for (const img of document.querySelectorAll('img')) {
    if (img.currentSrc) img.setAttribute('src', img.currentSrc);
    img.removeAttribute('srcset');
    img.removeAttribute('loading');
  }
  const base = document.createElement('base');
  base.href = location.href;
  document.head.prepend(base);
  return '<!DOCTYPE html>\\n' + document.documentElement.outerHTML;
}
"""

_ID_RE = re.compile(r"^[0-9a-f]{32}$")
_LAST_BODY_CLOSE_RE = re.compile(r"</body>(?!.*</body>)", re.IGNORECASE | re.DOTALL)


@dataclass
class Snapshot:
    id: str
    url: str
    title: str
    site: dict


async def capture(url: str, storage_state: dict | None = None, proxy: ProxyConfig | None = None) -> Snapshot:
    """Load the page (logged in if `storage_state` is given) and save a safe copy.

    Blocked or error pages are still captured, so the user can see what the
    site returned; `site` says what went wrong.
    """
    _cleanup_old()
    async with browser.page(storage_state, proxy) as page:
        load = await browser.open(page, url)
        site = await siteinfo.analyze(page, load)
        try:
            title = await page.title()
            html = await page.evaluate(_SANITIZE_JS)
        except PlaywrightError as exc:
            raise ScrapeError(f"Could not capture {url}: {exc.message.splitlines()[0]}")
        final_url = page.url

    snapshot_id = uuid.uuid4().hex
    (SNAPSHOT_DIR / f"{snapshot_id}.html").write_text(html, encoding="utf-8")
    return Snapshot(id=snapshot_id, url=final_url, title=title, site=site)


def render(snapshot_id: str) -> tuple[str, str] | None:
    """Return (html, nonce) with the picker injected, or None if unknown/expired."""
    if not _ID_RE.match(snapshot_id):
        return None
    path = SNAPSHOT_DIR / f"{snapshot_id}.html"
    if not path.exists():
        return None
    html = path.read_text(encoding="utf-8")
    nonce = secrets.token_urlsafe(16)
    script = f'<script nonce="{nonce}">{PICKER_JS}</script>'
    # Find the position in the original string: lower() can change the length
    # of non-ASCII text (e.g. "İ"), which would shift an index taken from it.
    match = _LAST_BODY_CLOSE_RE.search(html)
    html = html[: match.start()] + script + html[match.start() :] if match else html + script
    return html, nonce


def cleanup_snapshots() -> int:
    cutoff = time.time() - SNAPSHOT_TTL_SECONDS
    count = 0
    for path in SNAPSHOT_DIR.glob("*.html"):
        if path.stat().st_mtime < cutoff:
            path.unlink(missing_ok=True)
            count += 1
    return count


def _cleanup_old() -> None:
    cleanup_snapshots()


async def cleanup_snapshots_forever() -> None:
    """Periodically purges expired snapshots in the background."""
    while True:
        try:
            _cleanup_old()
        except Exception:
            pass
        await asyncio.sleep(3600)
