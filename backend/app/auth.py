"""Authentication and role-based access control for Zenscrape operators."""

import hashlib
import hmac
import logging
import os
import secrets
import time
from typing import Annotated

from fastapi import Depends, HTTPException, Security, status
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer
from sqlalchemy import select
from sqlalchemy.orm import Session

from .config import DATA_DIR
from .crypto import decrypt_json, encrypt_json
from .db import SessionLocal, get_db
from .models import User, utcnow

log = logging.getLogger(__name__)

security_bearer = HTTPBearer(auto_error=False)


def hash_password(password: str) -> str:
    """Hash password using PBKDF2 HMAC SHA-256 with random 16-byte salt."""
    salt = secrets.token_bytes(16)
    dk = hashlib.pbkdf2_hmac("sha256", password.encode("utf-8"), salt, 100_000)
    return f"{salt.hex()}${dk.hex()}"


def verify_password(plain_password: str, hashed_password: str) -> bool:
    """Verify password against stored salt$hash."""
    try:
        salt_hex, hash_hex = hashed_password.split("$", 1)
        salt = bytes.fromhex(salt_hex)
        expected_hash = bytes.fromhex(hash_hex)
        actual_hash = hashlib.pbkdf2_hmac("sha256", plain_password.encode("utf-8"), salt, 100_000)
        return hmac.compare_digest(actual_hash, expected_hash)
    except Exception:
        return False


def create_token(user: User) -> str:
    """Create an encrypted session token with 30-day validity."""
    payload = {
        "user_id": user.id,
        "username": user.username,
        "role": user.role,
        "exp": int(time.time() + 30 * 86400),
    }
    return encrypt_json(payload)


def decode_token(token: str) -> dict:
    """Decode and validate session token."""
    try:
        data = decrypt_json(token)
        if not isinstance(data, dict):
            raise ValueError("Invalid payload")
        if data.get("exp", 0) < time.time():
            raise ValueError("Token expired")
        return data
    except Exception:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Invalid or expired session token",
            headers={"WWW-Authenticate": "Bearer"},
        )


def get_current_user(
    auth: Annotated[HTTPAuthorizationCredentials | None, Security(security_bearer)],
    db: Session = Depends(get_db),
) -> User:
    """Require an authenticated user from Bearer token."""
    if not auth or not auth.credentials:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Authentication required",
            headers={"WWW-Authenticate": "Bearer"},
        )

    data = decode_token(auth.credentials)
    user_id = data.get("user_id")
    user = db.get(User, user_id)
    if not user or not user.is_active:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="User not found or inactive",
        )
    return user


def require_admin(user: User = Depends(get_current_user)) -> User:
    """Require Admin or SuperAdmin privileges."""
    if user.role not in ("superadmin", "admin"):
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Admin privileges required for this action",
        )
    return user


def require_superadmin(user: User = Depends(get_current_user)) -> User:
    """Require SuperAdmin privileges."""
    if user.role != "superadmin":
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="SuperAdmin privileges required for this action",
        )
    return user


def init_superadmin() -> tuple[str, str] | None:
    """Seed the initial SuperAdmin account if no users exist in the database."""
    with SessionLocal() as db:
        existing = db.scalar(select(User).limit(1))
        if existing:
            return None

        username = os.environ.get("ZS_SUPERADMIN_USERNAME", "superadmin").strip() or "superadmin"
        email = os.environ.get("ZS_SUPERADMIN_EMAIL", "superadmin@zenscrape.local").strip() or "superadmin@zenscrape.local"
        initial_password = os.environ.get("ZS_SUPERADMIN_PASSWORD", "")
        if not initial_password:
            return None
        if len(initial_password) < 12:
            raise ValueError("ZS_SUPERADMIN_PASSWORD must be at least 12 characters.")

        user = User(
            username=username,
            email=email,
            password_hash=hash_password(initial_password),
            role="superadmin",
            is_active=True,
            created_at=utcnow(),
        )
        db.add(user)
        db.commit()
        log.info("Initialized default SuperAdmin account: %s", username)
        return username, initial_password
