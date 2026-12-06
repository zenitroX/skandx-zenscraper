"""Lightweight block, WAF, CAPTCHA, and login-wall detection for Playwright scrapers.

Trimmed from Zenscrape-2.0's siteinfo.py: skips robots.txt and CMS fingerprinting
to keep headless GitHub Actions ingestion fast and dependency-free.
"""

import re
from typing import Any, Dict, List, Optional
from urllib.parse import urlparse

_BLOCK_TITLE = re.compile(
    r"just a moment|attention required|access denied|are you a robot|robot check|"
    r"security check|pardon our interruption|request blocked|sorry! something went wrong|"
    r"verify you are human|unusual traffic|bot detection|^403 forbidden|^forbidden$|"
    r"captcha|too many requests",
    re.IGNORECASE,
)
_BLOCK_STATUS = {401, 403, 407, 429, 503}
_LOGIN_PATH = re.compile(r"log-?in|sign-?in|auth|sso|session|account", re.IGNORECASE)

_CHECK_JS = """
() => {
  const q = (s) => document.querySelector(s);
  const visible = (el) => !!el && !!(el.offsetWidth || el.offsetHeight || el.getClientRects().length);
  const any = (sels) => sels.some((s) => q(s));

  const captcha = [];
  if (any(['.g-recaptcha', 'iframe[src*="recaptcha"]'])) captcha.push('reCAPTCHA');
  if (any(['.h-captcha', 'iframe[src*="hcaptcha"]'])) captcha.push('hCaptcha');
  if (any(['.cf-turnstile', 'iframe[src*="challenges.cloudflare.com"]', '#challenge-form', '#challenge-running'])) captcha.push('Cloudflare challenge');
  if (any(['iframe[src*="captcha-delivery.com"]'])) captcha.push('DataDome CAPTCHA');
  if (any(['#px-captcha'])) captcha.push('PerimeterX CAPTCHA');
  if (any(['iframe[src*="arkoselabs"]', 'iframe[src*="funcaptcha"]'])) captcha.push('Arkose / FunCaptcha');

  const passwordField = [...document.querySelectorAll('input[type="password"]')].some(visible);
  const body = document.body;
  return {
    title: document.title || '',
    textLength: body ? body.innerText.length : 0,
    captcha,
    passwordField,
  };
}
"""


class PortalAccessError(Exception):
    """Raised when a target portal blocks automated access or requires login."""

    def __init__(
        self,
        portal_key: str,
        status: str,
        reason: str,
        http_status: Optional[int] = None,
        protection: Optional[List[str]] = None,
    ):
        super().__init__(reason)
        self.portal_key = portal_key
        self.status = status
        self.reason = reason
        self.http_status = http_status
        self.protection = protection or []


def detect_protection(headers: Dict[str, str], cookies: List[str]) -> List[str]:
    """Identify common WAF / anti-bot vendors from HTTP headers and cookie names."""
    h = {k.lower(): v.lower() for k, v in (headers or {}).items()}
    found = []
    if "cf-ray" in h or h.get("server") == "cloudflare":
        found.append("Cloudflare")
    if "akamai" in h.get("server", "") or any(k.startswith("x-akamai") for k in h) or any(
        c in ("_abck", "bm_sz", "ak_bmsc") for c in cookies
    ):
        found.append("Akamai")
    if "x-datadome" in h or "datadome" in cookies:
        found.append("DataDome")
    if any(c.startswith("_px") for c in cookies):
        found.append("PerimeterX / HUMAN")
    if "x-iinfo" in h or any(c.startswith(("incap_ses", "visid_incap")) for c in cookies):
        found.append("Imperva")
    if "x-sucuri-id" in h:
        found.append("Sucuri")
    if any(c.startswith("aws-waf-token") for c in cookies):
        found.append("AWS WAF")
    return found


def inspect_xhr_status(status: Optional[int], url: str = "") -> Optional[Dict[str, Any]]:
    """Detect WAF/rate-limit blocks on SPA XHR responses."""
    if status in _BLOCK_STATUS:
        return {
            "status": status,
            "verdict": "blocked",
            "reason": f"XHR endpoint returned HTTP {status}" + (f" ({url})" if url else ""),
        }
    return None


async def inspect_page_access(page: Any, response: Any, requested_url: str = "") -> Dict[str, Any]:
    """Evaluate a Playwright navigation response + DOM for blocks, CAPTCHAs, or login walls."""
    raw_status = getattr(response, "status", None) if response is not None else None
    status = raw_status if isinstance(raw_status, int) and not isinstance(raw_status, bool) else None
    raw_headers = getattr(response, "headers", None)
    headers = raw_headers if isinstance(raw_headers, dict) else {}
    raw_final_url = getattr(page, "url", "")
    final_url = raw_final_url if isinstance(raw_final_url, str) and raw_final_url else requested_url

    try:
        js = await page.evaluate(_CHECK_JS)
    except Exception:
        js = {"title": "", "textLength": 0, "captcha": [], "passwordField": False}

    try:
        cookies = [c.get("name", "") for c in await page.context.cookies()]
    except Exception:
        cookies = []

    protection = detect_protection(headers, cookies)
    title = js.get("title") or ""
    text_length = js.get("textLength") or 0
    captcha = js.get("captcha") or []
    password_field = bool(js.get("passwordField"))

    blocked_reason = None
    if status in _BLOCK_STATUS:
        blocked_reason = f"HTTP {status}"
    elif _BLOCK_TITLE.search(title):
        blocked_reason = f'Block/challenge page ("{title}")'
    elif captcha and text_length < 2000:
        blocked_reason = f"CAPTCHA challenge ({', '.join(captcha)})"

    redirected_to_login = bool(
        requested_url and final_url and final_url != requested_url and _LOGIN_PATH.search(urlparse(final_url).path)
    )
    login_wall = password_field and (redirected_to_login or text_length < 3000)

    verdict = "good"
    reason = None
    if blocked_reason:
        verdict = "blocked"
        reason = blocked_reason
    elif login_wall:
        verdict = "login_required"
        reason = "Portal redirected to a login wall"
    elif status and status >= 400:
        verdict = "blocked"
        reason = f"HTTP {status}"

    return {
        "status": status,
        "final_url": final_url,
        "protection": protection,
        "captcha": captcha,
        "login_wall": login_wall,
        "verdict": verdict,
        "reason": reason,
    }
