"""Pagination, detail pages, value clean-up and run progress."""

import time

import pytest

from app.extractor import clean
from app.schemas import FieldSpec


def _test(client, **spec):
    res = client.post("/api/templates/test", json=spec)
    assert res.status_code == 200, res.text
    body = res.json()
    assert body["error"] is None, body
    return body


PRODUCT_FIELDS = [
    {"name": "name", "selector": "a.name"},
    {"name": "link", "selector": "a.name", "attr": "href"},
    {"name": "price", "selector": ".price", "transform": "number"},
]


def _wait(client, run_id):
    for _ in range(300):
        run = client.get(f"/api/runs/{run_id}").json()
        if run["status"] in ("done", "failed"):
            return run
        time.sleep(0.1)
    raise AssertionError("run did not finish")


# ---------- pagination ----------


def test_next_link_pagination(client, site_url):
    body = _test(
        client,
        url=f"{site_url}/catalog",
        list_selector="li.product",
        fields=PRODUCT_FIELDS,
        pagination={"type": "next_button", "next_selector": "a.next", "max_pages": 2},
    )
    assert [r["name"] for r in body["rows"]] == [f"Product {n}" for n in range(1, 7)]
    assert body["rows"][0]["price"] == 1100.5  # "$1,100.50" cleaned to a number


def test_run_follows_next_link_until_the_end(client, site_url):
    template = client.post(
        "/api/templates",
        json={
            "name": "catalog",
            "url": f"{site_url}/catalog",
            "list_selector": "li.product",
            "fields": PRODUCT_FIELDS,
            "pagination": {"type": "next_button", "next_selector": "a.next", "max_pages": 10},
        },
    ).json()
    run = _wait(client, client.post(f"/api/templates/{template['id']}/runs").json()["id"])
    assert run["status"] == "done", run
    assert [r["name"] for r in run["rows"]] == [f"Product {n}" for n in range(1, 10)]
    assert "Collected 9 rows from 3 pages" in run["warnings"]
    assert run["progress"] is None  # cleared when finished


def test_url_pattern_pagination_stops_at_missing_page(client, site_url):
    body = _test(
        client,
        url=f"{site_url}/catalog",
        list_selector="li.product",
        fields=PRODUCT_FIELDS[:1],
        pagination={"type": "url_pattern", "url_pattern": f"{site_url}/catalog?page={{page}}", "max_pages": 2},
    )
    assert [r["name"] for r in body["rows"]] == [f"Product {n}" for n in range(1, 7)]


def test_javascript_next_button(client, site_url):
    body = _test(
        client,
        url=f"{site_url}/js-catalog.html",
        list_selector="li.row",
        fields=[{"name": "text", "selector": ":scope", "attr": "text"}],
        pagination={"type": "next_button", "next_selector": "button.next", "max_pages": 2},
    )
    assert [r["text"] for r in body["rows"]] == ["Page 1 item 1", "Page 1 item 2", "Page 2 item 1", "Page 2 item 2"]


def test_infinite_scroll(client, site_url):
    body = _test(
        client,
        url=f"{site_url}/infinite.html",
        list_selector="div.card",
        fields=[{"name": "text", "selector": ":scope"}],
        pagination={"type": "infinite_scroll", "max_pages": 20},
    )
    assert [r["text"] for r in body["rows"]] == [f"Card {n}" for n in range(1, 13)]


def test_load_more_button(client, site_url):
    body = _test(
        client,
        url=f"{site_url}/loadmore.html",
        list_selector="li.entry",
        fields=[{"name": "text", "selector": ":scope"}],
        pagination={"type": "load_more", "next_selector": "#more", "max_pages": 2},
    )
    # max_pages 2 = the first batch plus one click
    assert [r["text"] for r in body["rows"]] == [f"Entry {n}" for n in range(1, 7)]


def test_pagination_settings_are_validated(client, site_url):
    base = {"name": "t", "url": f"{site_url}/catalog", "fields": [{"name": "a", "selector": "a"}]}
    bad = [
        {"type": "next_button"},
        {"type": "url_pattern", "url_pattern": f"{site_url}/catalog?page=2"},
        {"type": "none", "max_pages": 0},
    ]
    for pagination in bad:
        assert client.post("/api/templates", json={**base, "pagination": pagination}).status_code == 422


# ---------- detail pages ----------


def test_detail_pages_add_fields(client, site_url):
    body = _test(
        client,
        url=f"{site_url}/catalog",
        list_selector="li.product",
        fields=PRODUCT_FIELDS,
        detail={
            "link_field": "link",
            "fields": [
                {"name": "sku", "selector": ".sku", "transform": "regex", "pattern": r"SKU: (\S+)"},
                {"name": "stock", "selector": ".stock", "transform": "integer"},
            ],
        },
    )
    assert [(r["name"], r["sku"], r["stock"]) for r in body["rows"]] == [
        ("Product 1", "ZS-1", 10),
        ("Product 2", "ZS-2", 20),
        ("Product 3", "ZS-3", 30),
    ]


def test_detail_pages_are_limited_in_tests(client, site_url):
    body = _test(
        client,
        url=f"{site_url}/catalog",
        list_selector="li.product",
        fields=PRODUCT_FIELDS,
        pagination={"type": "next_button", "next_selector": "a.next", "max_pages": 5},
        detail={"link_field": "link", "fields": [{"name": "sku", "selector": ".sku"}], "max_items": 50},
    )
    assert body["warnings"][0] == "Test limited to 2 pages and 3 detail pages; a real run collects everything"
    assert [r["sku"] for r in body["rows"]] == ["SKU: ZS-1", "SKU: ZS-2", "SKU: ZS-3", None, None, None]


def test_detail_link_field_must_exist(client, site_url):
    spec = {
        "name": "t",
        "url": f"{site_url}/catalog",
        "fields": PRODUCT_FIELDS,
        "detail": {"link_field": "nope", "fields": [{"name": "sku", "selector": ".sku"}]},
    }
    assert client.post("/api/templates", json=spec).status_code == 422
    spec["detail"] = {"link_field": "link", "fields": [{"name": "name", "selector": "h1"}]}
    assert client.post("/api/templates", json=spec).status_code == 422  # duplicate field name


# ---------- clean-up and waiting ----------


@pytest.mark.parametrize(
    ("transform", "text", "expected"),
    [
        ("number", "£51.77", 51.77),
        ("number", "$1,234.50", 1234.5),
        ("number", "1.234,50 €", 1234.5),
        ("number", "12,50 €", 12.5),
        ("number", "Price: 1 299 kr", 1299),
        ("number", "-3.5%", -3.5),
        ("number", "free", None),
        ("integer", "1,234 reviews", 1234),
        ("integer", "4.5 stars", 4),
    ],
)
def test_number_cleanup(transform, text, expected):
    assert clean(text, FieldSpec(name="x", selector="x", transform=transform)) == expected


def test_regex_cleanup_and_validation(client, site_url):
    f = FieldSpec(name="x", selector="x", transform="regex", pattern=r"star-rating (\w+)")
    assert clean("star-rating Three", f) == "Three"
    spec = {"name": "t", "url": f"{site_url}/shop.html", "fields": [{"name": "a", "selector": "a", "transform": "regex", "pattern": "("}]}
    assert client.post("/api/templates", json=spec).status_code == 422


def test_wait_for_missing_element_warns(client, site_url):
    body = _test(
        client,
        url=f"{site_url}/shop.html",
        fields=[{"name": "title", "selector": "h1"}],
        wait_for=".never-appears",
    )
    assert body["rows"] == [{"title": "Test Shop"}]
    assert any("did not appear" in w for w in body["warnings"])


# ---------- Next buttons on tables that are still loading ----------

BUSY_FIELDS = [{"name": "name", "selector": "td"}]


def test_next_button_retries_while_the_table_is_still_loading(client, site_url, monkeypatch):
    # The first click lands while the table ignores clicks; the retry moves on.
    # (Test runs stop at two pages, which is the step that failed on Bankeauctions.)
    monkeypatch.setattr("app.extractor.NEXT_PAGE_TIMEOUT_MS", 2000)
    body = _test(
        client,
        url=f"{site_url}/busy-table.html?busy=1500",
        list_selector="tr.row",
        fields=BUSY_FIELDS,
        pagination={"type": "next_button", "next_selector": ".next:not(.disabled)", "max_pages": 2},
    )
    assert [r["name"] for r in body["rows"]] == [f"Page {p} item {i}" for p in (1, 2) for i in (1, 2)], body["warnings"]
    assert not any("Could not open page" in w for w in body["warnings"])


def test_slow_next_page_is_not_advanced_twice(client, site_url, monkeypatch):
    # The page answers after the first wait ran out: the retry must not click again and skip a page.
    monkeypatch.setattr("app.extractor.NEXT_PAGE_TIMEOUT_MS", 600)
    body = _test(
        client,
        url=f"{site_url}/busy-table.html?busy=0&slow=900",
        list_selector="tr.row",
        fields=BUSY_FIELDS,
        pagination={"type": "next_button", "next_selector": ".next:not(.disabled)", "max_pages": 2},
    )
    # Page 2, not page 3: the late answer to the first click counts, with no second click.
    assert [r["name"] for r in body["rows"]] == [f"Page {p} item {i}" for p in (1, 2) for i in (1, 2)]


def test_next_button_that_never_responds_is_reported(client, site_url, monkeypatch):
    monkeypatch.setattr("app.extractor.NEXT_PAGE_TIMEOUT_MS", 300)
    monkeypatch.setattr("app.extractor.NEXT_PAGE_ATTEMPTS", 2)
    res = client.post("/api/templates/test", json={
        "url": f"{site_url}/busy-table.html?busy=600000",
        "list_selector": "tr.row",
        "fields": BUSY_FIELDS,
        "pagination": {"type": "next_button", "next_selector": ".next:not(.disabled)", "max_pages": 2},
    })
    body = res.json()
    assert [r["name"] for r in body["rows"]] == ["Page 1 item 1", "Page 1 item 2"]
    assert "Could not open page 2; the site did not respond to Next" in body["warnings"]
