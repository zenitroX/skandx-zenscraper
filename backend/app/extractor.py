"""Apply a template to live pages and return rows of data.

One run can cover several pages (pagination) and visit each row's own page
(detail pages); everything happens in one browser context, so cookies and the
proxy stay the same throughout, as for a single visitor.
"""

import hashlib
import json
import logging
import re
from collections.abc import Awaitable, Callable

from datetime import datetime, timedelta, timezone

from playwright.async_api import Error as PlaywrightError, Page
from playwright.async_api import TimeoutError as PlaywrightTimeoutError

from typing import Literal
from urllib.parse import parse_qs, quote, urlsplit

from . import siteinfo
from .browser import LoginExpired, ProxyConfig, ScrapeError, browser
from .schemas import FieldSpec, TemplateSpec

log = logging.getLogger(__name__)

Progress = Callable[[str], Awaitable[None]]

# Runs inside the page. Always returns a list of rows: one row per list item in
# list mode, otherwise a single row for the whole page.
_EXTRACT_JS = """
({ listSelector, fields }) => {
  const URL_ATTRS = ['href', 'src', 'action', 'poster', 'data-src'];
  const read = (el, attr) => {
    if (!el) return null;
    if (attr === 'text') return (el.innerText ?? el.textContent ?? '').trim();
    if (attr === 'html') return el.innerHTML.trim();
    const value = el.getAttribute(attr);
    if (value && URL_ATTRS.includes(attr)) {
      try { return new URL(value, document.baseURI).href; } catch { return value; }
    }
    return value;
  };
  const row = (item) => {
    const out = {};
    for (const f of fields) {
      const root = f.scope === 'page' || !item ? document : item;
      // ":scope" alone means the list item itself (querySelector only searches inside it)
      if (f.selector.trim() === ':scope' && root !== document) {
        out[f.name] = f.multiple ? [read(root, f.attr)] : read(root, f.attr);
        continue;
      }
      if (f.selector.startsWith('xpath=')) {
        const xpath = f.selector.slice(6);
        if (f.multiple) {
          const matches = document.evaluate(xpath, root, null, XPathResult.ORDERED_NODE_SNAPSHOT_TYPE, null);
          out[f.name] = Array.from({ length: matches.snapshotLength }, (_, i) => read(matches.snapshotItem(i), f.attr));
        } else {
          const match = document.evaluate(xpath, root, null, XPathResult.FIRST_ORDERED_NODE_TYPE, null);
          out[f.name] = read(match.singleNodeValue, f.attr);
        }
        continue;
      }
      out[f.name] = f.multiple
        ? [...root.querySelectorAll(f.selector)].map((el) => read(el, f.attr))
        : read(root.querySelector(f.selector), f.attr);
    }
    return out;
  };
  if (!listSelector) return [row(null)];
  return [...document.querySelectorAll(listSelector)].map(row);
}
"""

# A cheap fingerprint of the list, to tell whether clicking "Next" changed anything
# "Next" buttons that load the page with JavaScript: tries, wait per try, and settle time first
NEXT_PAGE_ATTEMPTS = 3
NEXT_PAGE_TIMEOUT_MS = 15000
NEXT_PAGE_SETTLE_MS = 8000

_LIST_SIGNATURE_JS = """
(listSelector) => {
  const items = listSelector ? document.querySelectorAll(listSelector) : [];
  if (listSelector && items.length === 0) return null;
  return location.href + '|' + items.length + '|' + (items[0] ? items[0].innerText.slice(0, 200) : document.body.innerText.slice(0, 500));
}
"""

_COUNT_JS = "(sel) => sel ? document.querySelectorAll(sel).length : document.body.scrollHeight"

# "Next" controls that are present but switched off on the last page
_DISABLED_JS = """
(el) => el.disabled || el.getAttribute('aria-disabled') === 'true'
  || /(^|[\\s_-])(disabled|inactive)([\\s_-]|$)/i.test(el.className || '')
  || !(el.offsetWidth || el.offsetHeight || el.getClientRects().length)
"""


async def _noop(_: str) -> None:
    pass


async def extract(
    spec: TemplateSpec,
    storage_state: dict | None = None,
    proxy: ProxyConfig | None = None,
    *,
    using_login: bool = False,
    progress: Progress = _noop,
    priority: Literal["interactive", "batch"] = "interactive",
    start_page: int = 1,
    cached_auctions: dict | None = None,
    notice_history: tuple[set[str], dict[str, int]] | None = None,
) -> tuple[list[dict], list[str], dict, dict]:
    """Returns (rows, warnings, site info of the first page, cookies after the visit).

    Raises ScrapeError (with .site when the page loaded) if the site blocked us
    or, when `using_login`, the saved login has expired.
    """
    warnings: list[str] = []
    async with browser.page(storage_state, proxy, priority=priority) as page:
        load = await browser.open(page, spec.url)
        site = await siteinfo.analyze(page, load)
        siteinfo.check_access(site, using_login=using_login)
        await _wait_for(page, spec.wait_for, warnings)

        if spec.detail and spec.detail.strategy == "bankeauctions":
            region = spec.detail.bankeauctions_region
            if region:
                await _filter_bankeauctions_state(page, region.expected_state, region.filter_value)
            elif spec.detail.bankeauctions_state:
                await _filter_bankeauctions_state(page, "Tamil Nadu", "24")

        if spec.detail and spec.detail.resume_batches:
            for number in range(1, start_page):
                if not await _go_next(page, spec.pagination.next_selector, spec.list_selector, using_login):
                    next_button = await page.query_selector(spec.pagination.next_selector)
                    if next_button and not await next_button.evaluate(_DISABLED_JS):
                        # The site still offers a next page: this was a failed move, not the end.
                        # Fail the run so the next one retries the same batch.
                        raise ScrapeError(f"Could not move from page {number} to page {number + 1}. Try the run again.")
                    site["bankeauctions_next_page"] = 1
                    return [], ["Reached the end of the results. The next batch starts on page one."], site, await page.context.storage_state()

        if spec.detail and spec.detail.baanknet_catalog:
            rows = await _baanknet_notice_links(page, spec, warnings, progress)
            pages = 1
        else:
            rows, pages = await _collect_pages(page, spec, using_login, warnings, progress)
        if spec.detail and spec.detail.resume_batches:
            next_button = await page.query_selector(spec.pagination.next_selector)
            has_next = next_button and not await next_button.evaluate(_DISABLED_JS)
            site["bankeauctions_next_page"] = start_page + pages if has_next else 1
            site["bankeauctions_start_page"] = start_page
        if spec.pagination.type != "none" and not (spec.detail and spec.detail.baanknet_catalog):
            warnings.insert(0, f"Collected {len(rows)} rows from {pages} page{'s' if pages != 1 else ''}")
        if not (spec.detail and spec.detail.baanknet_catalog):
            rows = [_clean_row(r, spec.fields) for r in rows]

        if spec.detail and spec.detail.strategy == "bankeauctions":
            rows = await _visit_bankeauctions_details(page, spec, rows, warnings, progress, cached_auctions)
        elif spec.detail and spec.detail.strategy == "bank_notice":
            from .bank_notices import collect_notices

            try:
                source_url = page.url
                if spec.detail.notice_detail_selector:
                    rows = await _notice_links_on_details(page, spec.detail, rows, warnings, progress)
                batch = {"history": notice_history or (set(), {}), "summary": {},
                         "checked_urls": [], "failed_urls": []}
                rows = await collect_notices(source_url, spec.detail, rows, warnings, progress, batch=batch)
                site["notice_batch"] = batch["summary"]
                site["notice_checked_urls"] = batch["checked_urls"]
                site["notice_failed_urls"] = batch["failed_urls"]
            except ScrapeError as exc:
                exc.site = site
                raise
        elif spec.detail:
            await _visit_details(page, spec, rows, using_login, warnings, progress)
        state = await page.context.storage_state()
    if spec.detail and spec.detail.strategy == "bank_notice":
        return rows, warnings, site, state
    return rows, check(rows, spec) + warnings, site, state


# ---------- one page ----------


async def _notice_links_on_details(page, detail, rows, warnings, progress):
    origin = urlsplit(page.url).netloc
    link_field = detail.link_field
    fields = [
        FieldSpec(name=link_field, selector=":scope", attr="href"),
        FieldSpec(name="notice_title", selector=":scope"),
    ]
    urls = list(dict.fromkeys(
        row[link_field] for row in rows if isinstance(row.get(link_field), str) and row[link_field]
    ))
    total = min(len(urls), 25)
    if len(urls) > total:
        warnings.append(f"Checking the first {total} of {len(urls)} notice detail links.")
    links = []
    for index, url in enumerate(urls[:total], 1):
        await progress(f"Notice detail page {index} of {total}")
        try:
            if urlsplit(url).scheme != "https" or urlsplit(url).netloc != origin:
                warnings.append(f"Notice detail page {index} is outside the source's HTTPS origin.")
                continue
            load = await browser.open(page, url)
            await _check_page(page, load, False)
            if urlsplit(page.url).scheme != "https" or urlsplit(page.url).netloc != origin:
                warnings.append(f"Notice detail page {index} redirected outside the source's HTTPS origin.")
                continue
            await page.locator(detail.notice_detail_selector).first.wait_for(timeout=4000)
            matches = await _rows_on_page(page, detail.notice_detail_selector, fields)
            links.extend({**match, "source_listing_url": page.url} for match in matches)
        except (PlaywrightTimeoutError, ScrapeError):
            warnings.append(f"Notice detail page {index} could not be read or had no matching documents.")
    return links


async def _baanknet_notice_links(page, spec, warnings, progress):
    catalog = urlsplit(page.url)
    if catalog.scheme != "https" or catalog.netloc != "baanknet.com" or catalog.path != "/property-listing":
        raise ScrapeError("Baanknet redirected away from the property catalog.")
    buttons = page.locator("button").filter(has_text=re.compile(r"^\s*View Details\s*$"))
    await buttons.first.wait_for(timeout=10000)
    if spec.pagination.type == "infinite_scroll":
        for _ in range(spec.pagination.max_pages):
            count = await buttons.count()
            if count >= 25:
                break
            await buttons.last.scroll_into_view_if_needed()
            await page.mouse.wheel(0, 1400)
            try:
                await buttons.nth(count).wait_for(timeout=6000)
            except PlaywrightTimeoutError:
                break
    count = await buttons.count()
    links = []
    if count > 25:
        warnings.append(f"Checking the first 25 of {count} loaded Baanknet properties.")
    for index in range(min(count, 25)):
        await progress(f"Checking Baanknet property {index + 1} of {min(count, 25)}")
        detail_page = None
        try:
            async with page.expect_popup(timeout=6000) as popup:
                await buttons.nth(index).click(timeout=6000)
            detail_page = await popup.value
            await detail_page.wait_for_load_state("domcontentloaded", timeout=10000)
            detail_url = detail_page.url
            detail = urlsplit(detail_url)
            if (detail.scheme != "https" or detail.netloc != "baanknet.com"
                    or not detail.path.startswith(("/property-detail/", "/view-property/"))):
                warnings.append(f"Baanknet property {index + 1} opened an unexpected detail page.")
                continue
            await detail_page.locator(spec.list_selector).first.wait_for(timeout=3000)
            for row in await _rows_on_page(detail_page, spec.list_selector, spec.fields):
                links.append({**_clean_row(row, spec.fields), "source_listing_url": detail_url})
        except PlaywrightTimeoutError:
            warnings.append(f"Baanknet property {index + 1} did not expose a notice in time.")
        finally:
            if detail_page is not None:
                await detail_page.close()
    return links


async def _rows_on_page(page: Page, list_selector: str | None, fields: list[FieldSpec]) -> list[dict]:
    try:
        return await page.evaluate(
            _EXTRACT_JS, {"listSelector": list_selector, "fields": [f.model_dump() for f in fields]}
        )
    except PlaywrightError as exc:
        # Usually an invalid CSS selector typed in by hand
        raise ScrapeError(f"Extraction failed: {exc.message.splitlines()[0]}")


async def _wait_for(page: Page, selector: str | None, warnings: list[str]) -> None:
    if not selector:
        return
    try:
        await page.wait_for_selector(selector, timeout=15000)
    except PlaywrightTimeoutError:
        warnings.append(f"'{selector}' did not appear within 15 seconds; scraped what was there")
    except PlaywrightError as exc:
        raise ScrapeError(f"Invalid 'wait for' selector: {exc.message.splitlines()[0]}")


async def _check_page(page: Page, load, using_login: bool) -> None:
    """After moving to another page: make sure it isn't a block or login page."""
    site = await siteinfo.analyze(page, load, check_robots=False)
    siteinfo.check_access(site, using_login=using_login)


# ---------- pagination ----------


async def _collect_pages(page, spec, using_login, warnings, progress) -> tuple[list[dict], int]:
    pg = spec.pagination
    list_sel = spec.list_selector

    if pg.type == "infinite_scroll":
        await _scroll_until_done(page, list_sel, pg.max_pages, progress)
        return await _rows_on_page(page, list_sel, spec.fields), 1
    if pg.type == "load_more":
        clicks = await _click_load_more(page, pg.next_selector, list_sel, pg.max_pages, progress)
        return await _rows_on_page(page, list_sel, spec.fields), clicks + 1

    rows = await _rows_on_page(page, list_sel, spec.fields)
    pages = 1
    for number in range(2, pg.max_pages + 1):
        if pg.type == "next_button":
            moved = await _go_next(page, pg.next_selector, list_sel, using_login)
            if not moved:
                next_button = await page.query_selector(pg.next_selector)
                if next_button and not await next_button.evaluate(_DISABLED_JS):
                    warnings.append(f"Could not open page {number}; the site did not respond to Next")
                break
        elif pg.type == "url_pattern":
            load = await browser.open(page, pg.url_pattern.replace("{page}", str(number)))
            if load.status and load.status == 404:
                break
            await _check_page(page, load, using_login)
        else:
            break
        await progress(f"Page {number} of up to {pg.max_pages}")
        await _wait_for(page, spec.wait_for, warnings)
        page_rows = await _rows_on_page(page, list_sel, spec.fields)
        if not page_rows or (list_sel is None and page_rows == rows[-1:]):
            break  # ran past the last page
        rows += page_rows
        pages = number
    else:
        if pg.type in ("next_button", "url_pattern") and pg.max_pages > 1:
            warnings.append(f"Stopped at the page limit ({pg.max_pages}); there may be more pages")
    return rows, pages


async def _go_next(page: Page, selector: str, list_sel: str | None, using_login: bool) -> bool:
    """Move to the next page. Returns False when there is no next page."""
    try:
        el = await page.query_selector(selector)
    except PlaywrightError as exc:
        raise ScrapeError(f"Invalid 'Next' selector: {exc.message.splitlines()[0]}")
    if not el or await el.evaluate(_DISABLED_JS):
        return False
    # A real link: open its address (more reliable than clicking)
    href = await el.evaluate("(e) => { const a = e.closest('a[href]'); return a ? a.href : null; }")
    if href and not href.startswith("javascript:") and href.split("#")[0] != page.url.split("#")[0]:
        load = await browser.open(page, href)
        await _check_page(page, load, using_login)
        return True
    # A button that loads the next page with JavaScript: click and watch for change.
    # Tables such as DataTables ignore clicks while they are still loading, so wait for the
    # page to settle first and click again if nothing changed. A retry is skipped when the
    # earlier click landed late, so a slow page is never advanced twice.
    changed = (
        f"(before) => {{ const s = ({_LIST_SIGNATURE_JS})({_js_str(list_sel)}); return s !== null && s !== before; }}"
    )
    before = None
    for _attempt in range(NEXT_PAGE_ATTEMPTS):
        try:
            await page.wait_for_load_state("networkidle", timeout=NEXT_PAGE_SETTLE_MS)
        except PlaywrightTimeoutError:
            pass
        if before is None:
            before = await page.evaluate(_LIST_SIGNATURE_JS, list_sel)
        elif await page.evaluate(changed, before):
            break
        el = await page.query_selector(selector)
        if not el or await el.evaluate(_DISABLED_JS):
            return False
        await el.click()
        try:
            await page.wait_for_function(changed, arg=before, timeout=NEXT_PAGE_TIMEOUT_MS)
            break
        except PlaywrightTimeoutError:
            continue
    else:
        return False
    try:
        await page.wait_for_load_state("networkidle", timeout=5000)
    except PlaywrightTimeoutError:
        pass
    return True


async def _scroll_until_done(page: Page, list_sel: str | None, max_rounds: int, progress) -> None:
    """Scroll to the bottom repeatedly until no new items appear."""
    unchanged = 0
    for round_ in range(1, max_rounds):
        before = await page.evaluate(_COUNT_JS, list_sel)
        await page.mouse.wheel(0, 20000)
        await page.evaluate("window.scrollTo(0, document.body.scrollHeight)")
        try:
            await page.wait_for_function(f"(n) => ({_COUNT_JS})({_js_str(list_sel)}) > n", arg=before, timeout=6000)
            unchanged = 0
            await progress(f"Scrolled {round_} time{'s' if round_ > 1 else ''}, {await page.evaluate(_COUNT_JS, list_sel)} items")
        except PlaywrightTimeoutError:
            unchanged += 1
            if unchanged >= 2:
                break


async def _click_load_more(page: Page, selector: str, list_sel: str | None, max_clicks: int, progress) -> int:
    clicks = 0
    for _ in range(max_clicks - 1):
        try:
            el = await page.query_selector(selector)
        except PlaywrightError as exc:
            raise ScrapeError(f"Invalid 'Load more' selector: {exc.message.splitlines()[0]}")
        if not el or await el.evaluate(_DISABLED_JS):
            break
        before = await page.evaluate(_COUNT_JS, list_sel)
        await el.scroll_into_view_if_needed()
        await el.click()
        try:
            await page.wait_for_function(f"(n) => ({_COUNT_JS})({_js_str(list_sel)}) > n", arg=before, timeout=10000)
        except PlaywrightTimeoutError:
            break
        clicks += 1
        await progress(f"Clicked 'load more' {clicks} time{'s' if clicks > 1 else ''}")
    return clicks


def _js_str(value: str | None) -> str:
    return json.dumps(value)


# ---------- detail pages ----------


_TAMIL_NADU_DISTRICTS = {
    "ariyalur", "chengalpattu", "chennai", "coimbatore", "cuddalore", "dharmapuri",
    "dindigul", "erode", "kallakurichi", "kancheepuram", "kanchipuram", "kanniyakumari",
    "kanyakumari", "karur", "krishnagiri", "madurai", "mayiladuthurai", "nagapattinam",
    "namakkal", "nilgiris", "perambalur", "pudukkottai", "ramanathapuram", "ranipet",
    "salem", "sivaganga", "tenkasi", "thanjavur", "theni", "thiruvallur", "thiruvarur",
    "thoothukudi", "tiruchirappalli", "tirunelveli", "tirupathur", "tiruppur", "tiruvallur",
    "tiruvannamalai", "tiruvarur", "vellore", "viluppuram", "villupuram", "virudhunagar",
}


async def _filter_bankeauctions_state(page: Page, label: str, value: str) -> None:
    origin = urlsplit(page.url)
    if origin.scheme != "https" or origin.hostname not in ("bankeauctions.com", "www.bankeauctions.com"):
        raise ScrapeError(f"The {label} filter requires the Bankeauctions results page.")

    def filtered_response(response):
        url = urlsplit(response.url)
        return (url.hostname == origin.hostname and "/home/liveAuctionDatatable/" in url.path
                and parse_qs(url.query).get("state") == [value] and response.ok)

    try:
        await page.locator("#state").select_option(value, timeout=8000)
        async with page.expect_response(filtered_response, timeout=12000) as pending:
            await page.get_by_role("button", name="Search", exact=True).click(timeout=8000)
        response = await pending.value
        data = (await response.json()).get("aaData", [])
        if data:
            await page.locator("tbody tr td:nth-child(2)").get_by_text(str(data[0][1]), exact=True).first.wait_for(timeout=8000)
        else:
            await page.locator("tbody tr td.dataTables_empty").wait_for(timeout=8000)
    except (PlaywrightError, ValueError, IndexError, AttributeError) as exc:
        raise ScrapeError(f"Could not confirm that Bankeauctions applied the {label} filter.") from exc


_TAMIL_NADU_DISTRICT_ALIASES = {
    "tirupur": "tiruppur", "tuticorin": "thoothukudi", "trichy": "tiruchirappalli",
}
_OUTSIDE_TAMIL_NADU = re.compile(r"\b(?:kerala|karnataka|andhra\s+pradesh|telangana)\b", re.IGNORECASE)


def _district_name(value: str) -> str:
    name = value.strip().casefold()
    return _TAMIL_NADU_DISTRICT_ALIASES.get(name, name)


def _is_verified_tamil_nadu(row: dict) -> bool:
    description = row.get("property_description") or ""
    if _OUTSIDE_TAMIL_NADU.search(description):
        return False
    revenue_districts = re.findall(r"\b([a-z]+)\s+revenue\s+dist(?:rict)?\b", description, re.IGNORECASE)
    if revenue_districts:
        return all(_district_name(district) in _TAMIL_NADU_DISTRICTS for district in revenue_districts)
    if re.search(r"\btamil\s*nadu\b", description, re.IGNORECASE):
        return True
    districts = {_district_name(name) for name in re.findall(
        r"\b([a-z]+)\s+dist(?:rict)?\b", description, re.IGNORECASE
    ) if name.casefold() not in {"registration", "regn", "revenue"}}
    if districts:
        return districts <= _TAMIL_NADU_DISTRICTS
    registration = {_district_name(name) for name in re.findall(
        r"\b([a-z]+)\s+(?:registration|regn\.?)\s+dist(?:rict)?\b", description, re.IGNORECASE
    )}
    location = _district_name(row.get("location") or "")
    return location in _TAMIL_NADU_DISTRICTS and location in registration


def _is_verified_region(row, region) -> bool:
    description = " ".join((row.get("property_description") or "").casefold().split())
    location = " ".join((row.get("location") or "").casefold().split())
    districts = [" ".join(district.casefold().split()) for district in region.districts]
    district_pattern = "|".join(re.escape(name) for name in sorted(districts, key=len, reverse=True))
    state_pattern = "|".join(re.escape(" ".join(name.casefold().split()))
                             for name in [region.expected_state, *region.state_aliases])
    district_label = r"(?:\s+revenue)?\s+dist(?:rict)?\b"
    district_matches = list(re.finditer(rf"\b(?:{district_pattern}){district_label}", description))
    district_ends = {match.end() for match in district_matches}
    for label in re.finditer(r"\bdist(?:rict)?\b", description):
        if label.end() in district_ends:
            continue
        prefix = description[:label.start()].rstrip()
        if not re.search(r"\b(?:registration|regn\.?|sub|judicial|civil)$", prefix):
            return False
    if district_matches or re.search(rf"\b(?:{state_pattern})\b", description):
        return True
    return location in districts and bool(re.search(
        rf"\b{re.escape(location)}\s+(?:registration|regn\.?)\s+dist(?:rict)?\b", description
    ))


def _bankeauctions_link(row: dict) -> str | None:
    property_id = row.get("source_property_id")
    parts = [row.get(key) for key in ("source_category", "source_subcategory", "location")]
    if not re.fullmatch(r"[0-9]+", property_id or "") or not all(parts):
        return None
    category, subcategory, location = (part.lower().replace(" ", "-") for part in parts)
    location = location.replace("(", "").replace(")", "")
    path = quote(f"{category}-{subcategory}-{location}-{property_id}", safe="-")
    return f"https://www.bankeauctions.com/{path}"


_BANKEAUCTIONS_INTERNAL_FIELDS = {"source_property_id", "source_category", "source_subcategory", "detail_auction_id"}


async def _visit_bankeauctions_details(page, spec, rows, warnings, progress, cached_auctions=None):
    origin = urlsplit(spec.url)
    if origin.scheme != "https" or origin.hostname not in ("bankeauctions.com", "www.bankeauctions.com"):
        raise ScrapeError("The Bankeauctions bulk preset requires the Bankeauctions website.")
    cities = {city.strip().casefold() for city in spec.detail.bankeauctions_cities if city.strip()}
    if cities:
        rows = [row for row in rows if (row.get("location") or "").strip().casefold() in cities]
        if not rows:
            warnings.append("No rows in this batch matched the selected cities.")
            return []

    pending, reused = [], []
    for row in rows:
        row[spec.detail.link_field] = _bankeauctions_link(row)
        if spec.detail.resume_batches:
            fingerprint = hashlib.sha256(json.dumps(row, sort_keys=True).encode()).hexdigest()
            row["source_index_fingerprint"] = fingerprint
            cached = (cached_auctions or {}).get(row.get("auction_id"))
            if cached and cached.get("source_index_fingerprint") == fingerprint:
                reused.append(cached)
                continue
        pending.append(row)

    if pending:
        await _visit_details(page, spec, pending, False, warnings, progress)
    if reused:
        warnings.append(f"Reused {len(reused)} recently checked auctions without reopening their detail pages.")
    verified = {row["auction_id"]: row for row in reused}
    skipped = 0
    attention = {}
    for row in pending:
        link = row.pop(spec.detail.link_field, None)
        event = row.pop("detail_auction_id", None)
        for internal in _BANKEAUCTIONS_INTERNAL_FIELDS:
            row.pop(internal, None)
        if link and event and event == row.get("auction_id") and row.get("source_listing_url") == link and row.get("auction_date"):
            region = spec.detail.bankeauctions_region
            expected_state = region.expected_state if region else (
                "Tamil Nadu" if spec.detail.bankeauctions_state else None
            )
            if expected_state:
                location_verified = _is_verified_region(row, region) if region else _is_verified_tamil_nadu(row)
                if not location_verified:
                    if event not in attention:
                        warnings.append(f"Event {event} needs a location check: {link}")
                    row["location_review"] = "needs_attention"
                    row["location_review_state"] = expected_state
                    row.pop("state", None)
                    attention.setdefault(event, row)
                    continue
                row["state"] = expected_state
            if spec.detail.resume_batches:
                row["source_checked_at"] = datetime.now(timezone.utc).isoformat()
            verified.setdefault(event, row)
        else:
            skipped += 1
    if skipped:
        warnings.append(f"Skipped {skipped} Bankeauctions rows without a verified source and auction start.")
    if attention:
        warnings.append(f"Flagged {len(attention)} unique auctions for staff location review.")
    if not verified and not attention and spec.detail.resume_batches:
        return []
    if not verified and not attention:
        raise ScrapeError("No Bankeauctions detail pages matched the event IDs and auction start times.")
    auctions = list(verified.values()) + [row for event, row in attention.items() if event not in verified]
    if spec.detail.resume_batches:
        auctions.sort(key=lambda row: (row.get("location") or "").casefold())
    return auctions


async def _visit_details(page, spec: TemplateSpec, rows, using_login, warnings, progress) -> None:
    detail = spec.detail
    targets = [r for r in rows if isinstance(r.get(detail.link_field), str) and r[detail.link_field].startswith("http")]
    if len(targets) > detail.max_items:
        warnings.append(f"Opened detail pages for the first {detail.max_items} of {len(targets)} rows (limit)")
        targets = targets[: detail.max_items]
    if len(targets) < len(rows):
        missing = len(rows) - len(targets)
        if missing and len(targets) < detail.max_items:
            warnings.append(f"{missing} row{'s' if missing > 1 else ''} had no link in '{detail.link_field}'")

    for row in rows:  # every row gets the detail columns, even without a link
        row.update({f.name: None for f in detail.fields})
    failed = 0
    for i, row in enumerate(targets, 1):
        await progress(f"Detail page {i} of {len(targets)}")
        try:
            load = await browser.open(page, row[detail.link_field])
            await _check_page(page, load, using_login)
            selector = ".detl-left" if detail.strategy == "bankeauctions" else spec.wait_for
            await _wait_for(page, selector, [])
            values = (await _rows_on_page(page, None, detail.fields))[0]
        except LoginExpired:
            raise
        except ScrapeError as exc:
            failed += 1
            log.info("detail page %s failed: %s", row[detail.link_field], exc)
            if exc.site and exc.site.get("blocked"):
                if detail.resume_batches:
                    raise
                warnings.append(f"The site blocked detail page {i}; stopped opening detail pages")
                break
            values = {}
        row.update(_clean_row(values, detail.fields))
    if failed:
        warnings.append(f"{failed} detail page{'s' if failed > 1 else ''} could not be loaded")


# ---------- cleaning values ----------

_NUMBER = re.compile(r"-?\d[\d.,'\s]*")


def _clean_row(row: dict, fields: list[FieldSpec]) -> dict:
    for f in fields:
        if f.transform != "none" and f.name in row:
            value = row[f.name]
            row[f.name] = [clean(v, f) for v in value] if isinstance(value, list) else clean(value, f)
    return row


def clean(value, f: FieldSpec):
    if value is None:
        return None
    text = str(value)
    if f.transform == "india_datetime":
        try:
            date = datetime.strptime(text.strip(), "%d %b %Y %H:%M")
        except ValueError:
            return None
        return date.replace(tzinfo=timezone(timedelta(hours=5, minutes=30))).isoformat()
    if f.transform == "regex":
        m = re.search(f.pattern, text)
        if not m:
            return None
        return m.group(1) if m.groups() else m.group(0)
    match = _NUMBER.search(text)
    if not match:
        return None
    number = _parse_number(match.group(0))
    if f.transform == "integer" and number is not None:
        return int(number)
    return number


def _decimal_sep(token: str) -> str | None:
    """Guess the decimal separator: "1,234.5" -> ".", "1.234,5" -> ",", "12,50" -> ","."""
    token = token.strip()
    last_dot, last_comma = token.rfind("."), token.rfind(",")
    if last_dot >= 0 and last_comma >= 0:
        return "." if last_dot > last_comma else ","
    sep = "." if last_dot >= 0 else "," if last_comma >= 0 else None
    if sep and token.count(sep) == 1 and len(token) - token.rfind(sep) - 1 != 3:
        return sep  # "12.5", "12,50": not a thousands group
    return None


def _parse_number(token: str) -> float | int | None:
    token = re.sub(r"[\s']", "", token).rstrip(".,")
    sep = _decimal_sep(token)
    negative = token.startswith("-")
    if sep:
        whole, _, frac = token.rpartition(sep)
        whole = re.sub(r"\D", "", whole)
        number = float(f"{whole or 0}.{frac}")
    else:
        digits = re.sub(r"\D", "", token)
        if not digits:
            return None
        number = int(digits)
    return -number if negative else number


def check(rows: list[dict], spec: TemplateSpec) -> list[str]:
    """Spot signs that the site changed and the template needs fixing."""
    if not rows:
        return [f"List selector '{spec.list_selector}' matched no items on the page"]
    warnings = []
    fields = spec.fields + (spec.detail.fields if spec.detail else [])
    if spec.detail and spec.detail.strategy == "bankeauctions":
        fields = [field for field in fields if field.name not in _BANKEAUCTIONS_INTERNAL_FIELDS]
    for f in fields:
        if all(_is_empty(r.get(f.name)) for r in rows):
            warnings.append(f"Field '{f.name}' is empty everywhere; its selector may be broken")
    return warnings


def _is_empty(value) -> bool:
    return value is None or value == "" or value == []
