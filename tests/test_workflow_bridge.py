from types import SimpleNamespace

import pytest

from workflow_bridge import ScraperAPI, collect_source, direct_draft, selected_templates


EXPORT = {
    "bank_name": "Fixture Bank",
    "district": "Chennai",
    "source_property_id": "fixture-asset-200",
    "reserve_price": "INR 2,00,000",
    "emd": "20,000",
    "source_listing_url": "https://example.invalid/auction/200",
    "source_pdf_url": "https://example.invalid/notice.pdf",
    "images": ["https://example.invalid/image.jpg", "file:///local.jpg"],
}


def test_workflow_requires_explicit_portal_mapping():
    assert selected_templates("iob", {"iob": 7}) == [("iob", 7)]
    with pytest.raises(ValueError, match="baanknet"):
        selected_templates("all", {"iob": 7})
    with pytest.raises(ValueError, match="positive template IDs"):
        selected_templates("iob", {"iob": True})


def test_workflow_keeps_source_links_and_requires_actual_emd():
    draft, pdf, images = direct_draft(EXPORT)
    assert draft.auction_date is None
    assert draft.reserve_price_inr == 200000
    assert draft.emd_amount_inr == 20000
    assert draft.bidding_portal_url == EXPORT["source_listing_url"]
    assert pdf == EXPORT["source_pdf_url"]
    assert images == [EXPORT["images"][0]]
    with pytest.raises(ValueError, match="explicit INR amount"):
        direct_draft({**EXPORT, "emd": None})


def test_compatibility_writer_preserves_existing_rows_and_reports_incomplete_data():
    writes = []

    def write(*args, **kwargs):
        writes.append((args, kwargs))
        return None

    api = SimpleNamespace(run=lambda _: (42, [EXPORT, {}]))
    result = collect_source(api, SimpleNamespace(upsert_property=write), "iob", 7)
    assert result == {
        "status": "completed", "zenscrape_run_id": 42, "scraped": 0,
        "skipped": 2, "incomplete": 1, "write_failures": 0,
    }
    assert writes[0][1]["insert_only"] is True
    assert writes[0][1]["source_pdf_url"] == EXPORT["source_pdf_url"]


def test_bridge_uses_existing_api_routes_and_rejects_another_schedule(monkeypatch):
    api = ScraperAPI("https://scraper.example.invalid", "fixture")
    replies = {
        "/api/templates/7": {"schedule_enabled": False},
        "/api/templates/7/runs": {"id": 42},
        "/api/runs/42": {"status": "done"},
        "/api/runs/42/export?format=json": [EXPORT],
    }
    calls = []

    def request(path, method="GET"):
        calls.append((path, method))
        return replies[path]

    monkeypatch.setattr(api, "request", request)
    assert api.run(7) == (42, [EXPORT])
    assert calls[1] == ("/api/templates/7/runs", "POST")
    replies["/api/templates/7"]["schedule_enabled"] = True
    with pytest.raises(ValueError, match="Disable"):
        api.run(7)
