"""Saved logins: loading, saving and cookie import."""

from datetime import datetime

from fastapi import HTTPException
from sqlalchemy.orm import Session

from .crypto import decrypt_json, encrypt_json
from .models import LoginProfile, utcnow


def get_profile(db: Session, profile_id: int) -> LoginProfile:
    profile = db.get(LoginProfile, profile_id)
    if not profile:
        raise HTTPException(404, "Login profile not found")
    return profile


def load_state(db: Session, profile_id: int | None) -> dict | None:
    """Storage state for a profile (None when no profile is used)."""
    if profile_id is None:
        return None
    profile = get_profile(db, profile_id)
    if not profile.state_encrypted:
        raise HTTPException(409, f"Login profile '{profile.name}' has no saved login yet")
    profile.last_used_at = utcnow()
    db.commit()
    return decrypt_json(profile.state_encrypted)


def save_state(db: Session, profile: LoginProfile, state: dict) -> None:
    profile.state_encrypted = encrypt_json(state)
    profile.cookie_count = len(state.get("cookies", []))
    profile.status = "ok"
    db.commit()


def mark_expired(db: Session, profile_id: int) -> None:
    profile = db.get(LoginProfile, profile_id)
    if profile:
        profile.status = "expired"
        db.commit()


_SAME_SITE = {"strict": "Strict", "lax": "Lax", "none": "None", "no_restriction": "None"}


def import_cookies(db: Session, profile: LoginProfile, cookies: list[dict]) -> int:
    """Merge cookies exported by a browser extension (e.g. Cookie-Editor, EditThisCookie)
    into the profile. Returns the number of cookies imported."""
    converted = []
    for c in cookies:
        if not c.get("name") or "value" not in c or not c.get("domain"):
            raise HTTPException(422, "Each cookie needs at least name, value and domain")
        cookie = {
            "name": c["name"],
            "value": str(c["value"]),
            "domain": c["domain"],
            "path": c.get("path") or "/",
            "httpOnly": bool(c.get("httpOnly", False)),
            "secure": bool(c.get("secure", False)),
            "sameSite": _SAME_SITE.get(str(c.get("sameSite", "")).lower(), "Lax"),
            "expires": -1,
        }
        expires = c.get("expirationDate", c.get("expires"))
        if isinstance(expires, (int, float)) and expires > 0:
            cookie["expires"] = float(expires)
        elif isinstance(expires, str):
            try:
                cookie["expires"] = datetime.fromisoformat(expires.replace("Z", "+00:00")).timestamp()
            except ValueError:
                pass
        if cookie["sameSite"] == "None":
            cookie["secure"] = True  # browsers reject SameSite=None without Secure
        converted.append(cookie)

    state = decrypt_json(profile.state_encrypted) if profile.state_encrypted else {"cookies": [], "origins": []}
    key = lambda c: (c["name"], c["domain"], c["path"])  # noqa: E731
    merged = {key(c): c for c in state.get("cookies", [])}
    merged.update({key(c): c for c in converted})
    state["cookies"] = list(merged.values())
    save_state(db, profile, state)
    return len(converted)
