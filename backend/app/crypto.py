"""Encryption for saved login sessions (they are as powerful as passwords)."""

import json

from cryptography.fernet import Fernet, InvalidToken

from .config import DATA_DIR, SECRET_KEY


def _load_key() -> bytes:
    if SECRET_KEY:
        return SECRET_KEY.encode()
    path = DATA_DIR / "secret.key"
    if not path.exists():
        DATA_DIR.mkdir(parents=True, exist_ok=True)
        path.write_bytes(Fernet.generate_key())
        path.chmod(0o600)
    return path.read_bytes().strip()


_fernet: Fernet | None = None


def _get() -> Fernet:
    global _fernet
    if _fernet is None:
        _fernet = Fernet(_load_key())
    return _fernet


def encrypt_json(value) -> str:
    return _get().encrypt(json.dumps(value).encode()).decode()


def decrypt_json(token: str):
    try:
        return json.loads(_get().decrypt(token.encode()))
    except InvalidToken:
        raise ValueError("Saved login can't be decrypted; was the secret key changed?")
