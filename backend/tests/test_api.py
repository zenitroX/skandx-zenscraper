import re
import time

LIST_TEMPLATE = {
    "list_selector": "li.product",
    "fields": [
        {"name": "name", "selector": "h2.name"},
        {"name": "price", "selector": "span.price"},
        {"name": "link", "selector": "a.link", "attr": "href"},
        {"name": "shop", "selector": "h1.site-title", "scope": "page"},
    ],
}


def test_preview_strips_scripts_and_injects_picker(client, site_url):
    res = client.post("/api/preview", json={"url": f"{site_url}/shop.html"})
    assert res.status_code == 200, res.text
    preview = res.json()
    assert preview["title"] == "Test Shop"

    page = client.get(f"/api/preview/{preview['id']}")
    assert page.status_code == 200
    html = page.text
    nonce = re.search(r"script-src 'nonce-([^']+)'", page.headers["content-security-policy"])[1]

    # The page's own script ran before capture, then was removed
    assert "Rendered by JavaScript" in html
    assert "getElementById('late')" not in html
    assert "onclick" not in html
    # The site's CSP meta tag would block our picker; it must be gone
    assert "Content-Security-Policy" not in html
    assert f'<base href="{site_url}/shop.html">' in html
    # The only script left is ours, carrying the nonce
    assert html.count("<script") == 1
    assert f'<script nonce="{nonce}">' in html


def test_preview_unknown_id(client):
    assert client.get("/api/preview/" + "0" * 32).status_code == 404
    assert client.get("/api/preview/../etc").status_code == 404


def test_preview_bad_url(client):
    assert client.post("/api/preview", json={"url": "ftp://example.com"}).status_code == 422


def test_extract_list(client, site_url):
    res = client.post("/api/templates/test", json={"url": f"{site_url}/shop.html", **LIST_TEMPLATE})
    assert res.status_code == 200, res.text
    body = res.json()
    assert body["rows"] == [
        {"name": "Blue Mug", "price": "$12.00", "link": f"{site_url}/p/1", "shop": "Test Shop"},
        {"name": "Red Mug", "price": "$14.50", "link": f"{site_url}/p/2", "shop": "Test Shop"},
        {"name": "Green Mug", "price": None, "link": f"{site_url}/p/3", "shop": "Test Shop"},
    ]
    assert body["warnings"] == []


def test_extract_single_page_and_multiple(client, site_url):
    spec = {
        "url": f"{site_url}/shop.html",
        "fields": [
            {"name": "title", "selector": "h1"},
            {"name": "images", "selector": "img", "attr": "alt", "multiple": True},
            {"name": "missing", "selector": ".does-not-exist"},
        ],
    }
    body = client.post("/api/templates/test", json=spec).json()
    assert body["rows"] == [
        {"title": "Test Shop", "images": ["Blue Mug", "Red Mug", "Green Mug"], "missing": None}
    ]
    assert body["warnings"] == ["Field 'missing' is empty everywhere; its selector may be broken"]


def test_extract_invalid_selector(client, site_url):
    spec = {"url": f"{site_url}/shop.html", "fields": [{"name": "x", "selector": "[[["}]}
    res = client.post("/api/templates/test", json=spec)
    assert res.status_code == 200
    assert "Extraction failed" in res.json()["error"]


def test_duplicate_field_names_rejected(client, site_url):
    spec = {
        "name": "dup",
        "url": f"{site_url}/shop.html",
        "fields": [{"name": "a", "selector": "h1"}, {"name": "a", "selector": "h2"}],
    }
    assert client.post("/api/templates", json=spec).status_code == 422


def test_template_run_and_export(client, site_url):
    created = client.post(
        "/api/templates", json={"name": "Mugs", "url": f"{site_url}/shop.html", **LIST_TEMPLATE}
    )
    assert created.status_code == 201, created.text
    tid = created.json()["id"]

    run = client.post(f"/api/templates/{tid}/runs")
    assert run.status_code == 202
    run_id = run.json()["id"]

    for _ in range(100):
        detail = client.get(f"/api/runs/{run_id}").json()
        if detail["status"] in ("done", "failed"):
            break
        time.sleep(0.1)
    assert detail["status"] == "done", detail
    assert detail["row_count"] == 3

    csv_text = client.get(f"/api/runs/{run_id}/export?format=csv").text
    assert csv_text.splitlines()[0] == "name,price,link,shop"
    assert "Green Mug,," in csv_text

    assert [r["id"] for r in client.get(f"/api/templates/{tid}/runs").json()] == [run_id]

    # Editing the template doesn't change what an old run recorded
    updated = {**created.json(), "name": "Mugs v2", "list_selector": None}
    assert client.put(f"/api/templates/{tid}", json=updated).status_code == 200
    assert client.get(f"/api/runs/{run_id}").json()["spec"]["list_selector"] == "li.product"

    assert client.delete(f"/api/templates/{tid}").status_code == 204
    assert client.get(f"/api/runs/{run_id}").status_code == 404


def test_picker_injected_after_text_that_changes_length_when_lowercased(client, site_url):
    preview_id = client.post("/api/preview", json={"url": f"{site_url}/unicode.html"}).json()["id"]
    html = client.get(f"/api/preview/{preview_id}").text
    assert re.search(r"</p>\s*<script nonce=\"[^\"]+\">", html)
    assert html.rstrip().endswith("</script></body></html>")
