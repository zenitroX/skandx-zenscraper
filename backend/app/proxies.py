"""Proxy servers: loading, checking, and choosing the right one for a job."""

import json
import re

from fastapi import HTTPException
from playwright.async_api import Error as PlaywrightError
from sqlalchemy.orm import Session

from .browser import ProxyConfig, browser
from .config import NAV_TIMEOUT_MS, PROXY_CHECK_URL
from .crypto import decrypt_json
from .models import LoginProfile, Proxy, utcnow

# Hosting companies whose IP ranges sites treat as "not a real visitor"
_DATACENTER_ORG = re.compile(
    r"amazon|aws|google|microsoft|azure|digitalocean|ovh|hetzner|linode|akamai|vultr|"
    r"oracle|alibaba|tencent|contabo|leaseweb|choopa|scaleway|hosting|datacenter|data center|cloud",
    re.IGNORECASE,
)


def get_proxy(db: Session, proxy_id: int) -> Proxy:
    proxy = db.get(Proxy, proxy_id)
    if not proxy:
        raise HTTPException(404, "Proxy not found")
    return proxy


def to_config(proxy: Proxy) -> ProxyConfig:
    return ProxyConfig(
        server=proxy.server,
        username=proxy.username,
        password=decrypt_json(proxy.password_encrypted) if proxy.password_encrypted else None,
        timezone=proxy.timezone,
        locale=proxy.locale,
    )


def resolve(db: Session, proxy_id: int | None, login_profile_id: int | None) -> ProxyConfig | None:
    """The proxy for a job: the template's own, else the one its login was made with."""
    if proxy_id is None and login_profile_id is not None:
        profile = db.get(LoginProfile, login_profile_id)
        proxy_id = profile.proxy_id if profile else None
    return to_config(get_proxy(db, proxy_id)) if proxy_id is not None else None


async def check(proxy: ProxyConfig) -> dict:
    """Load an IP-info page through the proxy to see where traffic comes out."""
    result: dict = {"ok": False, "checked_at": utcnow().isoformat()}
    try:
        async with browser.page(proxy=proxy) as page:
            response = await page.goto(PROXY_CHECK_URL, timeout=NAV_TIMEOUT_MS)
            body = await page.evaluate("document.body.innerText")
    except PlaywrightError as exc:
        result["error"] = _friendly(exc.message)
        return result
    if not response or response.status >= 400:
        result["error"] = f"Check page answered HTTP {response.status if response else '?'}"
        return result
    try:
        info = json.loads(body)
    except ValueError:
        result["error"] = "The check page did not return IP information"
        return result
    org = info.get("org") or ""
    result.update(
        ok=True,
        ip=info.get("ip"),
        country=info.get("country"),
        city=info.get("city"),
        org=org or None,
        timezone=info.get("timezone"),
        datacenter=bool(_DATACENTER_ORG.search(org)),
    )
    return result


_PROXY_ERRORS = {
    "ERR_PROXY_CONNECTION_FAILED": "Could not connect to the proxy. Check the address and port.",
    "ERR_TUNNEL_CONNECTION_FAILED": "The proxy refused to connect to the website. Check the proxy's plan or allowed sites.",
    "ERR_PROXY_AUTH_UNSUPPORTED": "The proxy uses an unsupported login method.",
    "ERR_INVALID_AUTH_CREDENTIALS": "The proxy rejected the username or password.",
    "ERR_NO_SUPPORTED_PROXIES": "This proxy type is not supported.",
    "ERR_SOCKS_CONNECTION_FAILED": "Could not connect through the SOCKS proxy.",
    "ERR_NAME_NOT_RESOLVED": "The proxy address could not be found. Check the host name.",
    "ERR_TIMED_OUT": "The proxy did not answer in time.",
}


def _friendly(message: str) -> str:
    first = message.splitlines()[0]
    for code, text in _PROXY_ERRORS.items():
        if code in first:
            return f"{text} ({code})"
    return first.removeprefix("Page.goto: ")
