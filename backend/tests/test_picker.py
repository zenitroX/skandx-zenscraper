"""Drive the injected picker in a real browser and check the selectors it proposes."""

import pytest
from playwright.sync_api import sync_playwright

from app import snapshot


@pytest.fixture(scope="module")
def test_browser():
    with sync_playwright() as pw:
        browser = pw.chromium.launch()
        yield browser
        browser.close()


def open_picker(browser, client, url):
    """Snapshot `url` and open it with the picker in a real browser."""
    preview_id = client.post("/api/preview", json={"url": url}).json()["id"]
    html, _ = snapshot.render(preview_id)
    page = browser.new_page()
    # Top-level page: parent === window, so the picker's messages land here.
    page.add_init_script(
        "window.__zs = []; addEventListener('message', (e) => {"
        " if (e.data && e.data.source === 'zenscrape') window.__zs.push(e.data); });"
    )
    page.route("http://zenscrape.test/", lambda route: route.fulfill(body=html, content_type="text/html"))
    page.goto("http://zenscrape.test/")
    return page


@pytest.fixture(scope="module")
def picker_page(test_browser, client, site_url):
    page = open_picker(test_browser, client, f"{site_url}/shop.html")
    yield page
    page.close()


def pick(page, selector):
    page.evaluate("window.__zs = []")
    page.click(selector)
    # postMessage is delivered asynchronously
    return page.wait_for_function("window.__zs.find((m) => m.type === 'pick')").json_value()


def configure(page, list_selector=None, fields=()):
    page.evaluate(
        "(c) => postMessage({ source: 'zenscrape-panel', type: 'config', ...c }, '*')",
        {"listSelector": list_selector, "fields": list(fields)},
    )
    page.wait_for_timeout(50)


def test_pick_detects_list(picker_page):
    configure(picker_page)
    msg = pick(picker_page, "li.product:nth-of-type(2) span.price")
    assert msg["text"] == "$14.50"
    assert msg["similar"] == {"selector": "span.price", "count": 2}
    # Three product cards even though only two have a price
    assert msg["list"] == {"selector": "li.product", "count": 3, "relative": "span.price"}
    matches = picker_page.eval_on_selector_all(msg["unique"], "els => els.map(e => e.textContent)")
    assert matches == ["$14.50"]


def test_pick_inside_configured_list(picker_page):
    configure(picker_page, "li.product")
    msg = pick(picker_page, "li.product:nth-of-type(3) h2.name")
    assert msg["inList"] == {"relative": "h2.name", "found": 3, "total": 3}
    assert msg["attrs"] == {"class": "name"}


def test_pick_reports_attributes(picker_page, site_url):
    configure(picker_page)
    msg = pick(picker_page, "li.product:nth-of-type(1) img")
    assert msg["attrs"]["alt"] == "Blue Mug"
    # Image sources are made absolute when the snapshot is taken
    assert msg["attrs"]["src"] == f"{site_url}/img/1.jpg"


def test_clicks_do_not_navigate(picker_page):
    url = picker_page.url
    pick(picker_page, "li.product:nth-of-type(1) h2.name")
    assert picker_page.url == url


def test_highlights_follow_config(picker_page):
    configure(picker_page, "li.product", [{"name": "price", "selector": "span.price"}])
    assert picker_page.locator("zs-box.item").count() == 3
    assert picker_page.locator("zs-box.field").count() == 2


def test_plain_list_items_become_rows(test_browser, client, site_url):
    """Clicking an item in a list of plain <li>text</li> makes the item itself the row."""
    page = open_picker(test_browser, client, f"{site_url}/loadmore.html")
    msg = pick(page, "li.entry >> nth=1")
    assert msg["list"] == {"selector": "li.entry", "count": 3, "relative": ":scope"}
    configure(page, "li.entry", [{"name": "text", "selector": ":scope"}])
    assert page.locator("zs-box.field").count() == 3
    assert pick(page, "li.entry >> nth=2")["inList"] == {"relative": ":scope", "found": 3, "total": 3}
    page.close()
