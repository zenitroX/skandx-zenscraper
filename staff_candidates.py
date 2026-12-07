"""Stage exported auction records for staff verification."""

FIELD_ALIASES = {
    "property_title": ("property_title", "title", "asset"),
    "bank_name": ("bank_name", "bank"),
    "property_type": ("property_type", "asset_category"),
    "location": ("village_or_locality", "property_location", "location"),
    "district": ("district",),
    "state": ("state",),
    "asset_reference": ("asset_reference", "survey_number", "patta_or_door_no"),
    "property_description": ("property_description", "area_description"),
    "reserve_price": ("reserve_price_inr", "reserve_price", "property_price"),
    "emd": ("emd_amount_inr", "emd"),
    "auction_date": ("auction_date", "auction_datetime"),
    "submission_date": ("submission_date", "submission_deadline", "emd_last_date"),
    "source_listing_url": ("source_listing_url", "listing_url", "source_url"),
    "source_pdf_url": ("source_pdf_url", "notice_url", "pdf_url"),
}
REFERENCE_KEYS = ("auction_id", "property_id", "external_id", "id")
SOURCE_FIELDS = {alias for aliases in FIELD_ALIASES.values() for alias in aliases}
SOURCE_FIELDS.update(REFERENCE_KEYS + (
    "auction_documents_url", "survey_numbers", "possession_type", "location_review",
    "location_review_state", "index_emd", "index_reserve_price",
))


def field_value(row, names):
    for name in names:
        value = row.get(name)
        if type(value) in (str, int, float) and str(value).strip():
            return str(value).strip()
    return ""


def stage_export(client, job, run_id, rows):
    candidates = {}
    invalid = 0
    for row in rows:
        external_ref = field_value(row, REFERENCE_KEYS) if isinstance(row, dict) else ""
        if not external_ref or len(external_ref) > 240:
            invalid += 1
            continue
        if external_ref in candidates:
            continue
        needs_location_review = row.get("location_review") == "needs_attention"
        raw_fields = {
            name: str(value)[:8000]
            for name, value in row.items()
            if name in SOURCE_FIELDS and value is not None
        }
        draft_fields = {
            field: value[:8000] for field, aliases in FIELD_ALIASES.items()
            if (value := field_value(row, aliases))
        }
        if needs_location_review:
            draft_fields.pop("state", None)
        candidates[external_ref] = {
            "scrape_run_id": job["id"],
            "zenscrape_template_id": job["zenscrape_template_id"],
            "zenscrape_run_id": run_id,
            "external_ref": external_ref,
            "raw_fields": raw_fields,
            "draft_fields": draft_fields,
            "needs_location_review": needs_location_review,
        }

    staged = 0
    if candidates:
        response = client.table("auction_import_candidates").upsert(
            list(candidates.values()), on_conflict="zenscrape_template_id,external_ref",
            ignore_duplicates=True,
        ).execute()
        staged = len(response.data)
    duplicates = len(rows) - staged - invalid
    return {
        "status": "failed" if invalid and not candidates else "completed",
        "zenscrape_run_id": run_id,
        "found": len(rows),
        "staged": staged,
        "duplicates": duplicates,
        "incomplete": invalid,
        "scraped": 0,
        "skipped": invalid + duplicates,
    }
