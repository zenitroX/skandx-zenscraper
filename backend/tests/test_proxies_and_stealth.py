"""Proxies, stealth patches, retries and cookies kept between runs."""

from conftest import PROXY_PASS, PROXY_USER, _TestProxyHandler


def _proxy(client, proxy_server, password=PROXY_PASS, **extra):
    res = client.post(
        "/api/proxies",
        json={"name": "Test proxy", "server": proxy_server, "username": PROXY_USER, "password": password, **extra},
    )
    assert res.status_code == 201, res.text
    return res.json()


def _wait(client, run_id):
    import time

    for _ in range(150):
        run = client.get(f"/api/runs/{run_id}").json()
        if run["status"] in ("done", "failed"):
            return run
        time.sleep(0.1)
    raise AssertionError("run did not finish")


# ---------- proxy settings ----------


def test_proxy_address_is_validated(client):
    ok = client.post("/api/proxies", json={"name": "a", "server": "proxy.example.com:8080"})
    assert ok.status_code == 201
    assert ok.json()["server"] == "http://proxy.example.com:8080"
    assert ok.json()["has_password"] is False

    for bad in ["ftp://h:1", "http://nohost", "http://user:pw@h:8080"]:
        assert client.post("/api/proxies", json={"name": "b", "server": bad}).status_code == 422


def test_proxy_password_is_never_returned(client, proxy_server):
    proxy = _proxy(client, proxy_server)
    assert proxy["has_password"] is True
    assert PROXY_PASS not in str(proxy)
    # Updating without a password keeps the saved one
    body = {"name": "Renamed", "server": proxy_server, "username": PROXY_USER}
    assert client.put(f"/api/proxies/{proxy['id']}", json=body).json()["has_password"] is True


def test_proxy_check_reports_ip_and_sets_timezone(client, proxy_server):
    proxy = _proxy(client, proxy_server)
    checked = client.post(f"/api/proxies/{proxy['id']}/check").json()
    check = checked["last_check"]
    assert check["ok"] is True
    assert check["ip"] == "203.0.113.7"
    assert check["country"] == "DE"
    assert check["datacenter"] is True  # "Example Hosting" is a hosting company
    assert checked["timezone"] == "Europe/Berlin"


def test_proxy_check_with_wrong_password_fails(client, proxy_server):
    proxy = _proxy(client, proxy_server, password="wrong")
    check = client.post(f"/api/proxies/{proxy['id']}/check").json()["last_check"]
    assert check["ok"] is False
    assert check["error"]


# ---------- browsing through a proxy ----------


def test_pages_load_through_the_proxy_with_matching_timezone(client, proxy_server):
    proxy = _proxy(client, proxy_server, timezone="Asia/Tokyo", locale="de-DE")
    _TestProxyHandler.seen_hosts.clear()

    # shop.test only exists inside the test proxy, so loading it proves routing
    preview = client.post("/api/preview", json={"url": "http://shop.test/shop.html", "proxy_id": proxy["id"]})
    assert preview.status_code == 200, preview.text
    assert preview.json()["title"] == "Test Shop"
    assert "shop.test" in _TestProxyHandler.seen_hosts

    spec = {
        "url": "http://shop.test/fingerprint.html",
        "proxy_id": proxy["id"],
        "fields": [{"name": "tz", "selector": "#tz"}, {"name": "langs", "selector": "#langs"}],
    }
    result = client.post("/api/templates/test", json=spec).json()
    assert result["error"] is None, result
    assert result["rows"] == [{"tz": "Asia/Tokyo", "langs": "de-DE,de"}]


def test_login_profile_proxy_is_used_by_default(client, proxy_server):
    proxy = _proxy(client, proxy_server)
    profile = client.post(
        "/api/login-profiles",
        json={"name": "Via proxy", "start_url": "http://shop.test/login.html", "proxy_id": proxy["id"]},
    ).json()
    assert profile["proxy_id"] == proxy["id"]
    client.post(
        f"/api/login-profiles/{profile['id']}/cookies",
        json=[{"name": "session", "value": "ok", "domain": "shop.test"}],
    )
    spec = {
        "url": "http://shop.test/members",
        "login_profile_id": profile["id"],  # no proxy_id: the login's proxy applies
        "fields": [{"name": "welcome", "selector": "h1.welcome"}],
    }
    result = client.post("/api/templates/test", json=spec).json()
    assert result["rows"] == [{"welcome": "Welcome back, member"}], result


def test_deleting_a_proxy_detaches_it(client, proxy_server, site_url):
    proxy = _proxy(client, proxy_server)
    template = client.post(
        "/api/templates",
        json={"name": "t", "url": f"{site_url}/shop.html", "proxy_id": proxy["id"], "fields": [{"name": "h", "selector": "h1"}]},
    ).json()
    assert client.delete(f"/api/proxies/{proxy['id']}").status_code == 204
    assert client.get(f"/api/templates/{template['id']}").json()["proxy_id"] is None


# ---------- stealth ----------


def test_browser_hides_server_fingerprint(client, site_url):
    spec = {
        "url": f"{site_url}/fingerprint.html",
        "fields": [{"name": n, "selector": f"#{n}"} for n in ("langs", "gpu", "native")],
    }
    row = client.post("/api/templates/test", json=spec).json()["rows"][0]
    assert row["langs"] == "en-US,en"
    assert "SwiftShader" not in row["gpu"]
    assert row["native"] == "function getParameter() { [native code] }"


def test_preview_hides_panel_address_from_target_site(client, site_url):
    preview_id = client.post("/api/preview", json={"url": f"{site_url}/shop.html"}).json()["id"]
    assert client.get(f"/api/preview/{preview_id}").headers["referrer-policy"] == "no-referrer"


# ---------- runs: retries and kept cookies ----------


def _template(client, url, fields):
    res = client.post("/api/templates", json={"name": "t", "url": url, "fields": fields})
    assert res.status_code == 201, res.text
    return res.json()["id"]


def test_blocked_run_is_retried(client, site_url):
    tid = _template(client, f"{site_url}/challenge.html", [{"name": "p", "selector": "p"}])
    run = _wait(client, client.post(f"/api/templates/{tid}/runs").json()["id"])
    assert run["status"] == "failed"
    assert run["attempts"] == 2  # first try + ZS_RUN_RETRIES=1
    assert run["error"].startswith("Blocked by the site")


def test_missing_page_is_not_retried(client, site_url):
    tid = _template(client, f"{site_url}/does-not-exist", [{"name": "p", "selector": "p"}])
    run = _wait(client, client.post(f"/api/templates/{tid}/runs").json()["id"])
    assert run["status"] == "failed"
    assert run["attempts"] == 1
    assert "HTTP 404" in run["error"]


def test_cookies_are_kept_between_runs(client, site_url):
    tid = _template(client, f"{site_url}/visits", [{"name": "visits", "selector": ".visits"}])
    counts = []
    for _ in range(3):
        run = _wait(client, client.post(f"/api/templates/{tid}/runs").json()["id"])
        assert run["status"] == "done", run
        counts.append(run["rows"][0]["visits"])
    assert counts == ["1", "2", "3"]

    # Pointing the template at another address starts with fresh cookies
    tpl = client.get(f"/api/templates/{tid}").json()
    client.put(f"/api/templates/{tid}", json={**tpl, "url": f"{site_url}/visits?x=1"})
    run = _wait(client, client.post(f"/api/templates/{tid}/runs").json()["id"])
    assert run["rows"][0]["visits"] == "1"
