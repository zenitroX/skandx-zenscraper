"""Re-scrapes of an existing auction_event_hash must not overwrite reviewed rows.

Ported from the legacy tests/test_pipeline.py (removed on this branch with the old crawler).
"""

from models.auction_schema import AssetCategory, ExtractedAuctionProperty, PossessionType


def _sample_upsert_property(**overrides):
    data = dict(
        bank_name="Canara Bank",
        asset_category=AssetCategory.LAND_PLOT,
        possession_type=PossessionType.PHYSICAL,
        survey_numbers=["10/1"],
        village_or_locality="Perur",
        district="Coimbatore",
        area_description="5 Cents",
        reserve_price_inr=2500000,
        emd_amount_inr=250000,
        auction_date="2026-12-20T11:00:00+05:30",
        borrower_name="Fresh Borrower",
    )
    data.update(overrides)
    return ExtractedAuctionProperty(**data)


def _mock_db_with_existing(existing_rows):
    from unittest.mock import MagicMock
    from database.supabase_client import AuctionDatabaseClient

    db = AuctionDatabaseClient(dry_run=True)
    db.dry_run = False
    mock_client = MagicMock()
    table = mock_client.table.return_value

    existing_exec = MagicMock()
    existing_exec.data = existing_rows
    table.select.return_value.eq.return_value.limit.return_value.execute.return_value = existing_exec
    # Prior-asset lookup for price drop: no prior auction
    table.select.return_value.eq.return_value.lt.return_value.order.return_value.limit.return_value.execute.return_value.data = []

    update_exec = MagicMock()
    update_exec.data = []
    table.update.return_value.eq.return_value.execute.return_value = update_exec
    upsert_exec = MagicMock()
    upsert_exec.data = []
    table.upsert.return_value.execute.return_value = upsert_exec
    db.client = mock_client
    return db, table


def test_rescrape_of_reviewed_row_only_touches_provenance_columns():
    """A published row keeps admin edits, media, verification and status; only provenance refreshes."""
    existing = {
        "auction_event_hash": "x",
        "review_status": "PUBLISHED",
        "publication_status": "PUBLISHED",
        "bank_name": "Canara Bank (edited)",
        "borrower_name": None,
        "reserve_price_inr": 2400000,
        "verification_dimensions": {"title": {"status": "verified"}},
        "risk_disclosures": ["Tenant in occupation"],
        "raw_extracted_json": {"images": ["https://cdn/admin.jpg"], "desc": "Admin copy"},
        "content_sha256": "old",
    }
    db, table = _mock_db_with_existing([existing])

    res = db.upsert_property(
        _sample_upsert_property(), source_portal="Baanknet", content_sha256="new", notice_pdf_url="https://s/n.pdf"
    )

    table.upsert.assert_not_called()
    patch = table.update.call_args[0][0]
    assert set(patch) == {"last_source_confirmed_at", "content_sha256", "notice_pdf_url"}
    assert patch["content_sha256"] == "new"
    assert res["review_status"] == "PUBLISHED"
    assert res["raw_extracted_json"]["desc"] == "Admin copy"


def test_rescrape_of_unreviewed_row_backfills_blank_columns_only():
    """An untouched draft gets blank fields backfilled but keeps every non-blank value."""
    existing = {
        "auction_event_hash": "x",
        "review_status": "NEEDS_MANUAL_REVIEW",
        "publication_status": "PENDING_ADMIN_APPROVAL",
        "bank_name": "Canara Bank",
        "borrower_name": None,
        "district": "Unknown",
        "reserve_price_inr": 2400000,
        "images": [],
        "verification_dimensions": {},
        "risk_disclosures": [],
        "raw_extracted_json": {"bank_name": "Canara Bank"},
    }
    db, table = _mock_db_with_existing([existing])

    db.upsert_property(_sample_upsert_property(), source_portal="Baanknet", image_urls=["https://s/i.jpg"])

    patch = table.update.call_args[0][0]
    assert patch["borrower_name"] == "Fresh Borrower"
    assert patch["district"] == "Coimbatore"
    assert patch["images"] == ["https://s/i.jpg"]
    for col in (
        "reserve_price_inr", "bank_name", "review_status", "publication_status", "review_notes",
        "verification_dimensions", "risk_disclosures", "raw_extracted_json", "slug",
    ):
        assert col not in patch, col


def test_admin_edited_row_is_not_backfilled():
    """Any status other than the scraper's insert state means a person touched the row."""
    from database.supabase_client import build_existing_row_patch

    existing = {"review_status": "NEEDS_MANUAL_REVIEW", "publication_status": "NEEDS_MANUAL_REVIEW", "borrower_name": ""}
    patch = build_existing_row_patch(existing, {"borrower_name": "X", "content_sha256": "h"})
    assert set(patch) == {"last_source_confirmed_at", "content_sha256"}


def test_new_event_is_inserted_without_overwriting_concurrent_rows():
    db, table = _mock_db_with_existing([])

    res = db.upsert_property(_sample_upsert_property(), source_portal="Baanknet")

    table.update.assert_not_called()
    assert table.upsert.call_args.kwargs == {"on_conflict": "auction_event_hash", "ignore_duplicates": True}
    payload = table.upsert.call_args[0][0]
    assert payload["review_status"] == "NEEDS_MANUAL_REVIEW"
    assert payload["publication_status"] == "PENDING_ADMIN_APPROVAL"
    assert payload["last_source_confirmed_at"]
    assert res["auction_event_hash"] == payload["auction_event_hash"]

