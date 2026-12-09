from uuid import uuid4

from app.auth import create_token, hash_password
from app.db import SessionLocal
from app.models import User


def test_viewer_can_read_but_cannot_mutate_after_role_change(client):
    username = "role-test-" + uuid4().hex
    with SessionLocal() as db:
        user = User(username=username, email=username + "@example.test", role="admin",
                    password_hash=hash_password("temporary test password"))
        db.add(user)
        db.commit()
        token = create_token(user)
        user.role = "viewer"
        db.commit()

    headers = {"Authorization": f"Bearer {token}"}
    assert client.get("/api/templates", headers=headers).status_code == 200
    assert client.get("/api/runs", headers=headers).status_code == 200
    for method, path in (
        ("POST", "/api/templates"), ("PUT", "/api/templates/1"),
        ("DELETE", "/api/templates/1"), ("POST", "/api/templates/1/runs"),
        ("DELETE", "/api/runs/1"), ("GET", "/api/proxies"),
        ("POST", "/api/login-sessions/test/save"),
    ):
        assert client.request(method, path, headers=headers).status_code == 403
