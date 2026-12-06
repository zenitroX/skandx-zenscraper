"""Site analysis, login profiles, the live login browser and cookie import."""

import json
import sqlite3
import time
from urllib.parse import urlparse

import pytest
from sqlalchemy import inspect

from app import db as app_db


# ---------- site info ----------


def test_preview_reports_site_info(client, site_url):
    site = client.post("/api/preview", json={"url": f"{site_url}/shop.html"}).json()["site"]
    assert site["status"] == 200
    assert site["verdict"] == "good"
    assert site["blocked"] is False
    assert site["login_wall"] is False
    assert site["stats"]["links"] == 3
    assert site["robots"] == {"url": f"{site_url}/robots.txt", "found": False, "allowed": True}
    assert site["notes"][0] == "Page loaded normally. Scraping should work."


def test_challenge_page_is_detected_as_blocked(client, site_url):
    site = client.post("/api/preview", json={"url": f"{site_url}/challenge.html"}).json()["site"]
    assert site["blocked"] is True
    assert site["verdict"] == "blocked"
    assert "Cloudflare challenge" in site["captcha"]

    spec = {"url": f"{site_url}/challenge.html", "fields": [{"name": "x", "selector": "p"}]}
    result = client.post("/api/templates/test", json=spec).json()
    assert result["error"].startswith("Blocked by the site")
    assert result["rows"] == []
    assert result["site"]["blocked"] is True


def test_http_403_is_shown_in_preview(client, site_url):
    res = client.post("/api/preview", json={"url": f"{site_url}/forbidden"})
    assert res.status_code == 200  # the user still sees what the site returned
    site = res.json()["site"]
    assert site["status"] == 403
    assert site["verdict"] == "blocked"


def test_login_redirect_is_detected(client, site_url):
    site = client.post("/api/preview", json={"url": f"{site_url}/members"}).json()["site"]
    assert site["final_url"].startswith(f"{site_url}/login.html")
    assert site["redirects"] == [f"{site_url}/members"]
    assert site["login_wall"] is True
    assert site["verdict"] == "warning"


# ---------- login profiles ----------


def _profile(client, site_url, name="Test account"):
    res = client.post("/api/login-profiles", json={"name": name, "start_url": f"{site_url}/login.html"})
    assert res.status_code == 201, res.text
    return res.json()


def test_profile_without_login_cannot_be_used(client, site_url):
    profile = _profile(client, site_url)
    assert profile["status"] == "never"
    res = client.post("/api/preview", json={"url": f"{site_url}/members", "login_profile_id": profile["id"]})
    assert res.status_code == 409


def test_cookie_import_logs_in(client, site_url):
    profile = _profile(client, site_url)
    cookies = [{"name": "session", "value": "ok", "domain": "127.0.0.1", "path": "/", "sameSite": "no_restriction"}]
    res = client.post(f"/api/login-profiles/{profile['id']}/cookies", json=cookies)
    assert res.status_code == 200, res.text
    assert res.json()["status"] == "ok"
    assert res.json()["cookie_count"] == 1

    spec = {
        "url": f"{site_url}/members",
        "fields": [{"name": "welcome", "selector": "h1.welcome"}],
        "login_profile_id": profile["id"],
    }
    result = client.post("/api/templates/test", json=spec).json()
    assert result["error"] is None
    assert result["rows"] == [{"welcome": "Welcome back, member"}]


def test_saved_logins_are_encrypted(client, site_url):
    profile = _profile(client, site_url)
    client.post(
        f"/api/login-profiles/{profile['id']}/cookies",
        json=[{"name": "session", "value": "super-secret-value", "domain": "127.0.0.1"}],
    )
    with app_db.engine.connect() as conn:
        raw = conn.exec_driver_sql(
            "SELECT state_encrypted FROM login_profiles WHERE id = ?", (profile["id"],)
        ).scalar()
    assert raw and "super-secret-value" not in raw


def test_expired_login_marks_profile_and_fails_run(client, site_url):
    profile = _profile(client, site_url)
    # A cookie the site doesn't accept: it redirects to the login page
    client.post(
        f"/api/login-profiles/{profile['id']}/cookies",
        json=[{"name": "session", "value": "stale", "domain": "127.0.0.1"}],
    )
    template = client.post(
        "/api/templates",
        json={
            "name": "Members",
            "url": f"{site_url}/members",
            "fields": [{"name": "welcome", "selector": "h1.welcome"}],
            "login_profile_id": profile["id"],
        },
    ).json()
    run_id = client.post(f"/api/templates/{template['id']}/runs").json()["id"]
    run = _wait(client, run_id)
    assert run["status"] == "failed"
    assert "login has expired" in run["error"]
    assert run["site"]["login_wall"] is True

    profiles = {p["id"]: p for p in client.get("/api/login-profiles").json()}
    assert profiles[profile["id"]]["status"] == "expired"

    # Deleting the profile detaches it from the template instead of failing
    assert client.delete(f"/api/login-profiles/{profile['id']}").status_code == 204
    assert client.get(f"/api/templates/{template['id']}").json()["login_profile_id"] is None


def test_live_login_session(client, site_url):
    profile = _profile(client, site_url, "Live")
    session = client.post(f"/api/login-profiles/{profile['id']}/session").json()

    with client.websocket_connect(f"/api/login-sessions/{session['id']}/ws") as ws:
        # The panel receives navigation events and JPEG frames of the live page.
        # Wait for a frame drawn after reaching the login page, as a user would.
        _wait_for_frame_after_nav(ws, "/login.html")

        # Fill in the form like a user would, then submit it
        ws.send_json({"type": "mouse", "action": "down", "x": 60, "y": 18})
        ws.send_json({"type": "mouse", "action": "up", "x": 60, "y": 18})
        ws.send_json({"type": "text", "text": "me@example.com"})
        ws.send_json({"type": "key", "action": "down", "key": "Enter"})
        ws.send_json({"type": "key", "action": "up", "key": "Enter"})
        _wait_for_frame_after_nav(ws, "/members")

    saved = client.post(f"/api/login-sessions/{session['id']}/save")
    assert saved.status_code == 200, saved.text
    assert saved.json()["status"] == "ok"
    # The session is closed after saving
    assert client.post(f"/api/login-sessions/{session['id']}/save").status_code == 404

    preview = client.post(
        "/api/preview", json={"url": f"{site_url}/members", "login_profile_id": profile["id"]}
    ).json()
    assert preview["title"] == "Members"
    assert preview["site"]["login_wall"] is False


def test_unknown_live_session_socket_is_refused(client):
    from starlette.websockets import WebSocketDisconnect

    with pytest.raises(WebSocketDisconnect):
        with client.websocket_connect("/api/login-sessions/nope/ws") as ws:
            ws.receive()


# ---------- database upgrades ----------


def test_old_database_gets_new_columns(tmp_path, monkeypatch):
    from sqlalchemy import create_engine

    path = tmp_path / "old.db"
    with sqlite3.connect(path) as conn:
        conn.execute(
            "CREATE TABLE templates (id INTEGER PRIMARY KEY, name VARCHAR(200), url TEXT, "
            "list_selector TEXT, fields JSON, created_at DATETIME, updated_at DATETIME)"
        )
        conn.execute("INSERT INTO templates (name, url, fields) VALUES ('old', 'https://x.test', '[]')")
    monkeypatch.setattr(app_db, "engine", create_engine(f"sqlite:///{path}"))
    app_db.init_db()
    columns = {c["name"] for c in inspect(app_db.engine).get_columns("templates")}
    assert "login_profile_id" in columns
    with sqlite3.connect(path) as conn:
        assert conn.execute("SELECT name FROM templates").fetchall() == [("old",)]


def _wait_for_frame_after_nav(ws, path_suffix):
    seen_nav = False
    while True:
        msg = ws.receive()
        if msg.get("text"):
            event = json.loads(msg["text"])
            if event["type"] == "nav" and urlparse(event["url"]).path.endswith(path_suffix):
                seen_nav = True
        elif msg.get("bytes") and seen_nav:
            assert msg["bytes"][:2] == b"\xff\xd8"  # JPEG
            return


def _wait(client, run_id):
    for _ in range(100):
        run = client.get(f"/api/runs/{run_id}").json()
        if run["status"] in ("done", "failed"):
            return run
        time.sleep(0.1)
    raise AssertionError("run did not finish")
