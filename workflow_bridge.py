"""Use Zenscrape exports while preserving Skandx's GitHub dispatch contract."""

import argparse
from datetime import datetime, timedelta, timezone
import json
import os
import re
import time
from urllib.parse import urlsplit
from urllib.request import HTTPRedirectHandler, Request, build_opener

from database.supabase_client import (
    AuctionDatabaseClient,
    ScrapeRunTracker,
    get_scrape_schedule_from_client,
    is_scheduled_run_due,
    mark_scheduled_run_on_client,
)
from models.auction_schema import AssetCategory, ExtractedAuctionProperty, PossessionType


PORTALS = ("baanknet", "canara", "iob", "sbi", "c1", "eauctionsindia")
INDIA_TIME = timezone(timedelta(hours=5, minutes=30))
MAX_RESPONSE_BYTES = 4 * 1024 * 1024


class NoRedirects(HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


class ScraperAPI:
    def __init__(self, origin, key):
        parsed = urlsplit(origin)
        if (parsed.scheme != "https" or not parsed.hostname or parsed.username or parsed.password
                or parsed.path not in ("", "/") or parsed.query or parsed.fragment or not key):
            raise ValueError("Set a Zenscrape HTTPS origin and API key for this workflow.")
        self.origin = origin.rstrip("/")
        self.key = key
        self.opener = build_opener(NoRedirects())
        self.deadline = time.monotonic() + 25 * 60

    def request(self, path, method="GET"):
        request = Request(self.origin + path, method=method, headers={
            "X-API-Key": self.key,
            "X-ZS-Staff-Queue": "true",
            "Accept": "application/json",
        })
        with self.opener.open(request, timeout=12) as response:
            payload = response.read(MAX_RESPONSE_BYTES + 1)
        if len(payload) > MAX_RESPONSE_BYTES:
            raise ValueError("The Zenscrape API response is too large.")
        return json.loads(payload)

    def start(self, template_id):
        if time.monotonic() >= self.deadline:
            raise TimeoutError("The scraper workflow reached its time limit.")
        template = self.request(f"/api/templates/{template_id}")
        if template.get("schedule_enabled"):
            raise ValueError("Disable this template's schedule before using the existing Skandx schedule.")
        run = self.request(f"/api/templates/{template_id}/runs", "POST")
        run_id = run.get("id")
        if type(run_id) is not int or run_id < 1:
            raise ValueError("Zenscrape did not return a valid run ID.")
        return run_id

    def wait(self, run_id):
        while time.monotonic() < self.deadline:
            status = self.request(f"/api/runs/{run_id}").get("status")
            if status == "done":
                rows = self.request(f"/api/runs/{run_id}/export?format=json")
                if not isinstance(rows, list):
                    raise ValueError("Zenscrape returned an invalid export.")
                return rows
            if status not in ("pending", "running"):
                raise RuntimeError(f"Zenscrape run {run_id} did not complete.")
            time.sleep(4)
        raise TimeoutError(f"Zenscrape run {run_id} exceeded the workflow time limit.")

    def run(self, template_id):
        run_id = self.start(template_id)
        return run_id, self.wait(run_id)


def selected_templates(portal, config):
    if not isinstance(config, dict) or any(
        name not in PORTALS or type(template) is not int or template < 1
        for name, template in config.items()
    ):
        raise ValueError("SKANDX_ZENSCRAPE_TEMPLATES must map known portals to positive template IDs.")
    if portal == "all":
        names = PORTALS
    elif portal == "banks":
        names = PORTALS[1:]
    else:
        names = (portal,)
    if missing := [name for name in names if name not in config]:
        raise ValueError(f"No verified template configured for: {', '.join(missing)}.")
    return [(name, config[name]) for name in names]


def web_url(value):
    if not isinstance(value, str):
        return None
    parsed = urlsplit(value)
    if parsed.scheme in ("https", "http") and parsed.hostname and not (parsed.username or parsed.password):
        return value
    return None


def direct_draft(row):
    def value(*names):
        for name in names:
            if isinstance(item := row.get(name), (str, int, float)) and not isinstance(item, bool):
                if text := str(item).strip():
                    return text
        return ""

    def amount(*names):
        text = re.sub(r"^(?:INR|Rs\.?|₹)\s*", "", value(*names), flags=re.IGNORECASE).replace(",", "")
        if not re.fullmatch(r"[0-9]{1,12}(?:\.0+)?", text):
            raise ValueError("The export needs an explicit INR amount.")
        return int(text.split(".")[0])

    if not isinstance(row, dict):
        raise ValueError("The export row is not an object.")
    reference = value("patta_or_door_no", "asset_reference", "source_property_id", "property_id", "auction_id")
    surveys = row.get("survey_numbers") or []
    date = value("auction_date", "auction_datetime")
    if date:
        parsed = datetime.fromisoformat(date)
        if parsed.tzinfo is None:
            raise ValueError("Auction date is missing a time zone.")
        if parsed.astimezone(INDIA_TIME).date() < datetime.now(INDIA_TIME).date():
            return None
    bank = value("bank_name", "bank")
    locality = value("village_or_locality", "property_location", "location", "district")
    if not bank or not locality or not (reference or surveys):
        raise ValueError("The draft needs a bank, location, and property reference.")
    asset = value("asset_category", "property_type").upper()
    possession = value("possession_type").upper()
    listing_url = web_url(value("source_listing_url", "listing_url", "bidding_portal_url"))
    pdf_url = web_url(value("source_pdf_url", "notice_url", "pdf_url"))
    raw_images = row.get("images")
    images = [url for item in raw_images if (url := web_url(item))] if isinstance(raw_images, list) else []
    property_data = ExtractedAuctionProperty(
        bank_name=bank,
        asset_category=asset if asset in AssetCategory._value2member_map_ else AssetCategory.OTHER,
        possession_type=possession if possession in PossessionType._value2member_map_ else PossessionType.UNKNOWN,
        survey_numbers=surveys,
        patta_or_door_no=reference or None,
        village_or_locality=locality,
        district=value("district") or None,
        state=value("state") or "Tamil Nadu",
        area_description=value("area_description", "property_description") or "See original notice",
        reserve_price_inr=amount("reserve_price_inr", "reserve_price"),
        emd_amount_inr=amount("emd_amount_inr", "emd"),
        auction_date=date or None,
        emd_last_date=value("submission_date", "emd_last_date") or None,
        bidding_portal_url=listing_url,
        images=images,
    )
    return property_data, pdf_url, images


def collect_source(api, database, portal, template_id):
    run_id, rows = api.run(template_id)
    return import_export(database, portal, run_id, rows)


def import_export(database, portal, run_id, rows):
    written = skipped = incomplete = write_failures = 0
    for row in rows:
        try:
            draft = direct_draft(row)
        except ValueError:
            incomplete += 1
            continue
        if draft is None:
            skipped += 1
            continue
        property_data, pdf_url, images = draft
        try:
            saved = database.upsert_property(
                property_data, portal, source_pdf_url=pdf_url, image_urls=images, insert_only=True,
            )
        except Exception:
            write_failures += 1
            continue
        if saved:
            written += 1
        else:
            skipped += 1
    status = "failed" if write_failures or (incomplete and not (written or skipped)) else "completed"
    return {
        "status": status, "zenscrape_run_id": run_id, "scraped": written,
        "skipped": skipped + incomplete, "incomplete": incomplete, "write_failures": write_failures,
    }


def run_workflow(args):
    database = AuctionDatabaseClient()
    if not database.client:
        raise ValueError("Configure Supabase credentials for the compatibility workflow.")
    scheduled = args.trigger_source == "schedule"
    portal = args.portal
    if scheduled:
        schedule = get_scrape_schedule_from_client(database.client)
        due, reason = is_scheduled_run_due(schedule)
        if not due:
            print(reason)
            return 0
        portal = schedule.get("portal", portal)
    tracker = ScrapeRunTracker(database, args.run_id or None, args.trigger_source, portal, args.github_run_id)
    if not tracker.start_run():
        raise RuntimeError("Could not start the Skandx scrape_runs record.")
    results = {}
    written = skipped = 0
    error = None
    try:
        template_map = json.loads(os.getenv("SKANDX_ZENSCRAPE_TEMPLATES", "{}"))
        templates = selected_templates(portal, template_map)
        api = ScraperAPI(os.getenv("ZENSCRAPE_URL", ""), os.getenv("ZENSCRAPE_API_KEY", ""))
        for source, template_id in templates:
            try:
                outcome = collect_source(api, database, source, template_id)
            except (OSError, ValueError, RuntimeError) as failure:
                outcome = {"status": "failed", "error": str(failure), "scraped": 0, "skipped": 0}
            results[source] = outcome
            written += outcome["scraped"]
            skipped += outcome["skipped"]
            tracker.update_progress(written, skipped, results)
        if any(result["status"] == "failed" for result in results.values()):
            error = "One or more sources failed. Inspect the source run results."
    except (OSError, ValueError, RuntimeError) as failure:
        error = str(failure)
    finally:
        tracker.finish_run("failed" if error else "completed", written, skipped, results, error)
    if error:
        print(error)
        return 1
    if scheduled:
        mark_scheduled_run_on_client(database.client)
    return 0


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--portal", default="all", choices=("all", "banks", *PORTALS))
    parser.add_argument("--run-id", default="")
    parser.add_argument("--trigger-source", default="workflow_dispatch")
    parser.add_argument("--github-run-id", default="")
    return run_workflow(parser.parse_args())


if __name__ == "__main__":
    raise SystemExit(main())
