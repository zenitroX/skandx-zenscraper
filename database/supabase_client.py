"""
Supabase client integration for auction ingestion engine.
Handles automated sanity checks, deduplication, price drop calculation,
and conflict-free upserts into PostgreSQL.
"""

import hashlib
import logging
from datetime import datetime, timezone
from typing import Any, Dict, List, Optional, Set, Tuple
from config.settings import get_settings
from database.fingerprint import generate_asset_fingerprint, generate_auction_event_hash
from models.auction_schema import ExtractedAuctionProperty, ReviewStatus

logger = logging.getLogger("auction_engine.database")


def evaluate_sanity(property_data: ExtractedAuctionProperty) -> Tuple[ReviewStatus, Optional[str]]:
    """
    Evaluate automated sanity checks on an extracted auction property.
    All ingested properties require manual admin approval before publication
    (never auto-published). Flags specific issues if:
      - EMD > 25% of reserve price or EMD <= 0 (standard SARFAESI EMD is 10%, max ~20-25%)
      - Reserve price < 50,000 INR (likely failed Lakh/Crore conversion)
      - Survey numbers list is empty
    """
    reasons: List[str] = []

    # 1. EMD validation
    max_allowed_emd = property_data.reserve_price_inr * 0.25
    if property_data.emd_amount_inr > max_allowed_emd:
        reasons.append(
            f"EMD ({property_data.emd_amount_inr}) exceeds 25% of reserve price ({property_data.reserve_price_inr})"
        )
    elif property_data.emd_amount_inr <= 0:
        reasons.append(f"Invalid non-positive EMD amount: {property_data.emd_amount_inr}")

    # 2. Reserve price sanity
    if property_data.reserve_price_inr < 50000:
        reasons.append(
            f"Reserve price ({property_data.reserve_price_inr}) is below 50,000 INR threshold"
        )

    # 3. Survey numbers presence
    if not property_data.survey_numbers or len(property_data.survey_numbers) == 0:
        reasons.append("No survey numbers or identification numbers extracted")

    # 4. Missing or unparseable auction date (never silently drop)
    if not property_data.auction_date:
        reasons.append("Missing or unparseable auction date")

    note = "; ".join(reasons) if reasons else "Awaiting manual admin approval"
    return ReviewStatus.NEEDS_MANUAL_REVIEW, note


def prepare_auction_record(
    property_data: ExtractedAuctionProperty,
    source_portal: str,
    source_pdf_url: Optional[str] = None,
    previous_price: Optional[int] = None,
    content_sha256: Optional[str] = None,
    notice_pdf_url: Optional[str] = None,
    image_urls: Optional[List[str]] = None,
) -> Dict[str, Any]:
    """
    Format and prepare an extracted auction property record into a database-ready dictionary.
    Computes fingerprint, event hash, review status, and price drop percentage.
    """
    asset_fp = generate_asset_fingerprint(
        bank_name=property_data.bank_name,
        district=property_data.district,
        survey_numbers=property_data.survey_numbers,
        fallback_id=property_data.patta_or_door_no or property_data.village_or_locality,
    )
    event_hash = generate_auction_event_hash(
        asset_fingerprint=asset_fp,
        auction_date_iso=property_data.auction_date,
    )

    review_status, review_notes = evaluate_sanity(property_data)

    price_drop_pct: Optional[float] = None
    prev_reserve: Optional[int] = None

    if previous_price is not None and previous_price > property_data.reserve_price_inr:
        prev_reserve = previous_price
        diff = previous_price - property_data.reserve_price_inr
        price_drop_pct = round((diff / previous_price) * 100.0, 2)

    boundaries_dict = None
    if property_data.boundaries:
        boundaries_dict = property_data.boundaries.model_dump(exclude_none=True)

    slug_base = "-".join(
        part for part in "".join(c if c.isalnum() else " " for c in (property_data.bank_name + " " + property_data.village_or_locality).lower()).split()
    ) or "auction"

    record: Dict[str, Any] = {
        "asset_fingerprint": asset_fp,
        "auction_event_hash": event_hash,
        "slug": f"{slug_base}-{event_hash[:8]}",
        "bank_name": property_data.bank_name,
        "branch_name": property_data.branch_name,
        "borrower_name": property_data.borrower_name,
        "asset_category": property_data.asset_category.value,
        "possession_type": property_data.possession_type.value,
        "survey_numbers": property_data.survey_numbers,
        "patta_or_door_no": property_data.patta_or_door_no,
        "village_or_locality": property_data.village_or_locality,
        "taluk": property_data.taluk,
        "district": property_data.district or "Unknown",
        "state": property_data.state,
        "pincode": property_data.pincode,
        "area_description": property_data.area_description,
        "area_sqft": property_data.area_sqft,
        "boundaries": boundaries_dict,
        "reserve_price_inr": property_data.reserve_price_inr,
        "previous_reserve_price_inr": prev_reserve,
        "price_drop_percentage": price_drop_pct,
        "emd_amount_inr": property_data.emd_amount_inr,
        "bid_increment_inr": property_data.bid_increment_inr,
        "emd_last_date": property_data.emd_last_date,
        "inspection_date_info": property_data.inspection_date_info,
        "auction_date": property_data.auction_date,
        "authorized_officer_name": property_data.authorized_officer_name,
        "contact_phone": property_data.contact_phone,
        "source_portal": source_portal,
        "source_pdf_url": source_pdf_url,
        "notice_pdf_url": notice_pdf_url or source_pdf_url,
        "bidding_portal_url": property_data.bidding_portal_url,
        "content_sha256": content_sha256,
        "images": image_urls if image_urls is not None else property_data.images,
        "review_status": review_status.value,
        "publication_status": "PENDING_ADMIN_APPROVAL",
        "review_notes": review_notes,
        "raw_extracted_json": property_data.model_dump(mode="json"),
    }
    return record


# Columns the scraper owns outright: they describe where and when the source was
# last seen, never what an admin decided. Always refreshed on re-scrape.
SCRAPER_OWNED_COLUMNS = ("content_sha256", "notice_pdf_url")

# Columns that are set once on insert and never changed by the scraper afterwards
# (identity, workflow state, and anything an admin or staff member curates).
NEVER_UPDATED_COLUMNS = frozenset({
    "id",
    "asset_fingerprint",
    "auction_event_hash",
    "slug",
    "review_status",
    "publication_status",
    "review_notes",
    "verification_dimensions",
    "risk_disclosures",
    "property_title",
    "raw_extracted_json",
    "created_at",
})

# The scraper's own insert state. A row in any other state has been touched by a person.
UNREVIEWED_REVIEW_STATUS = ReviewStatus.NEEDS_MANUAL_REVIEW.value
UNREVIEWED_PUBLICATION_STATUS = "PENDING_ADMIN_APPROVAL"

# Placeholder values the scraper itself writes when a field could not be extracted.
_PLACEHOLDER_STRINGS = {"unknown"}


def _is_blank(value: Any) -> bool:
    if value is None:
        return True
    if isinstance(value, str):
        return not value.strip() or value.strip().lower() in _PLACEHOLDER_STRINGS
    if isinstance(value, (list, dict)):
        return len(value) == 0
    return False


def is_row_unreviewed(existing_row: Dict[str, Any]) -> bool:
    """True if a row is still exactly as the scraper inserted it, workflow-wise."""
    return (
        (existing_row.get("review_status") or UNREVIEWED_REVIEW_STATUS) == UNREVIEWED_REVIEW_STATUS
        and (existing_row.get("publication_status") or UNREVIEWED_PUBLICATION_STATUS)
        == UNREVIEWED_PUBLICATION_STATUS
    )


def build_existing_row_patch(existing_row: Dict[str, Any], record: Dict[str, Any]) -> Dict[str, Any]:
    """
    Build the column patch for re-scraping an auction event that is already stored.

    - Scraper-owned provenance columns (content hash, stored notice URL) are refreshed,
      and last_source_confirmed_at is stamped.
    - While the row is still unreviewed, extracted columns that are blank in the
      database are backfilled. Non-blank values are never replaced.
    - Once an admin or staff member has moved the row out of its initial review state,
      only provenance columns change.
    - Workflow, verification, admin media (raw_extracted_json) and identity columns
      are never written.
    """
    patch: Dict[str, Any] = {
        "last_source_confirmed_at": datetime.now(timezone.utc).isoformat(),
    }
    for col in SCRAPER_OWNED_COLUMNS:
        if record.get(col):
            patch[col] = record[col]

    if not is_row_unreviewed(existing_row):
        return patch

    for col, value in record.items():
        if col in NEVER_UPDATED_COLUMNS or col in patch or _is_blank(value):
            continue
        if _is_blank(existing_row.get(col)):
            patch[col] = value
    return patch


class AuctionDatabaseClient:
    """Supabase client wrapper handling queries, price-drop checks, and upserts."""

    def __init__(
        self,
        supabase_url: Optional[str] = None,
        supabase_key: Optional[str] = None,
        dry_run: bool = False,
    ):
        settings = get_settings()
        self.url = supabase_url or settings.supabase_url
        self.key = supabase_key or settings.effective_supabase_key or settings.supabase_key
        self.dry_run = dry_run
        self.client = None

        if not self.dry_run and self.url and self.key:
            try:
                from supabase import create_client

                self.client = create_client(self.url, self.key)
                logger.info("Supabase client initialized successfully.")
            except Exception as e:
                logger.warning("Could not initialize Supabase client: %s. Operating in offline mode.", e)
        else:
            if not self.dry_run:
                logger.info("Supabase credentials not configured. Running in offline/dry-run mode.")

    def get_latest_prior_asset(
        self, asset_fingerprint: str, auction_date: str
    ) -> Optional[Dict[str, Any]]:
        """
        Query auction_properties for the latest prior auction of the same asset.
        Selects row where asset_fingerprint matches and auction_date < current auction_date,
        ordered by auction_date DESC LIMIT 1.
        """
        if not self.client or self.dry_run:
            return None

        try:
            response = (
                self.client.table("auction_properties")
                .select("id, reserve_price_inr, auction_date")
                .eq("asset_fingerprint", asset_fingerprint)
                .lt("auction_date", auction_date)
                .order("auction_date", desc=True)
                .limit(1)
                .execute()
            )
            if response.data and len(response.data) > 0:
                return response.data[0]
        except Exception as e:
            logger.error("Failed querying prior asset for fingerprint %s: %s", asset_fingerprint, e)

        return None

    def get_existing_document_hashes(self) -> Dict[str, str]:
        """Return {source_pdf_url: content_sha256} for check-before-upload deduplication."""
        hashes: Dict[str, str] = {}
        if not self.client or self.dry_run:
            return hashes
        try:
            page_size = 1000
            offset = 0
            while True:
                response = (
                    self.client.table("auction_properties")
                    .select("source_pdf_url, content_sha256")
                    .not_.is_("source_pdf_url", "null")
                    .order("id")
                    .range(offset, offset + page_size - 1)
                    .execute()
                )
                rows = response.data or []
                for row in rows:
                    url = row.get("source_pdf_url")
                    if url:
                        hashes[url] = row.get("content_sha256") or ""
                if len(rows) < page_size:
                    break
                offset += page_size
        except Exception as e:
            logger.warning("Failed fetching existing document hashes: %s", e)
        return hashes

    def is_document_unchanged(
        self,
        source_pdf_url: Optional[str],
        content_sha256: Optional[str],
        existing_hashes: Optional[Dict[str, str]] = None,
        existing_sha_set: Optional[Set[str]] = None,
    ) -> bool:
        """Check if a notice document with this URL or content hash is already stored unchanged."""
        if existing_hashes is not None:
            if content_sha256:
                if existing_sha_set is not None:
                    if content_sha256 in existing_sha_set:
                        return True
                elif content_sha256 in existing_hashes.values():
                    return True
            if source_pdf_url and source_pdf_url in existing_hashes:
                recorded_hash = existing_hashes[source_pdf_url]
                if not recorded_hash:
                    return False
                if not content_sha256 or recorded_hash == content_sha256:
                    return True
            return False

        if not self.client or self.dry_run:
            return False
        try:
            if content_sha256:
                res = (
                    self.client.table("auction_properties")
                    .select("id")
                    .eq("content_sha256", content_sha256)
                    .limit(1)
                    .execute()
                )
                if res.data:
                    return True
        except Exception as e:
            logger.debug("Document hash check skipped: %s", e)
        return False

    def upload_media_if_needed(
        self,
        bucket: str,
        storage_path: str,
        file_bytes: bytes,
        content_type: str,
    ) -> Optional[str]:
        """Idempotently upload compressed media to Supabase Storage and return its public URL."""
        if self.dry_run or not self.client or not file_bytes:
            return None
        try:
            storage = self.client.storage.from_(bucket)
            try:
                storage.upload(
                    path=storage_path,
                    file=file_bytes,
                    file_options={"content-type": content_type, "upsert": "false"},
                )
            except Exception as upload_exc:
                # 409 / Duplicate means identical content_sha256 file is already stored
                err_msg = str(upload_exc).lower()
                if "already exists" not in err_msg and "duplicate" not in err_msg and "409" not in err_msg:
                    logger.warning("Storage upload failed for %s/%s: %s", bucket, storage_path, upload_exc)
                    return None
            return storage.get_public_url(storage_path)
        except Exception as e:
            logger.warning("Supabase Storage error for %s/%s: %s", bucket, storage_path, e)
            return None

    def upload_notice_and_images(
        self,
        pdf_bytes: Optional[bytes] = None,
        pdf_sha256: Optional[str] = None,
        image_bytes_list: Optional[List[bytes]] = None,
    ) -> Tuple[Optional[str], List[str]]:
        """Upload PDF and compressed images to Supabase Storage, returning only public URLs."""
        notice_url: Optional[str] = None
        image_urls: List[str] = []

        if pdf_bytes:
            digest = pdf_sha256 or hashlib.sha256(pdf_bytes).hexdigest()
            notice_url = self.upload_media_if_needed(
                bucket="auction-notices",
                storage_path=f"notices/{digest[:24]}.pdf",
                file_bytes=pdf_bytes,
                content_type="application/pdf",
            )

        for idx, img_bytes in enumerate(image_bytes_list or []):
            if not img_bytes:
                continue
            img_digest = hashlib.sha256(img_bytes).hexdigest()
            url = self.upload_media_if_needed(
                bucket="auction-images",
                storage_path=f"images/{img_digest[:24]}_{idx}.jpg",
                file_bytes=img_bytes,
                content_type="image/jpeg",
            )
            if url:
                image_urls.append(url)

        return notice_url, image_urls

    def upsert_property(
        self,
        property_data: ExtractedAuctionProperty,
        source_portal: str,
        source_pdf_url: Optional[str] = None,
        content_sha256: Optional[str] = None,
        notice_pdf_url: Optional[str] = None,
        image_urls: Optional[List[str]] = None,
        *,
        insert_only: bool = False,
    ) -> Optional[Dict[str, Any]]:
        """
        Calculate price drops from prior auctions, format record, and write it to Supabase.

        New auction events are inserted in full. Existing events are only patched
        (see build_existing_row_patch), so admin edits, verification work, media and
        workflow status survive re-scrapes.
        """
        asset_fp = generate_asset_fingerprint(
            property_data.bank_name,
            property_data.district,
            property_data.survey_numbers,
            fallback_id=property_data.patta_or_door_no or property_data.village_or_locality,
        )

        prior_asset = (
            self.get_latest_prior_asset(asset_fp, property_data.auction_date)
            if property_data.auction_date
            else None
        )
        prev_price = prior_asset.get("reserve_price_inr") if prior_asset else None

        record = prepare_auction_record(
            property_data=property_data,
            source_portal=source_portal,
            source_pdf_url=source_pdf_url,
            previous_price=prev_price,
            content_sha256=content_sha256,
            notice_pdf_url=notice_pdf_url,
            image_urls=image_urls,
        )

        if self.dry_run or not self.client:
            logger.info(
                "[DRY-RUN] Record prepared for event %s (Bank: %s, District: %s, Reserve: ₹%s)",
                record["auction_event_hash"][:12],
                record["bank_name"],
                record["district"],
                f"{record['reserve_price_inr']:,}",
            )
            return record

        try:
            if insert_only:
                res = (
                    self.client.table("auction_properties")
                    .upsert(record, on_conflict="auction_event_hash", ignore_duplicates=True)
                    .execute()
                )
                return res.data[0] if res.data else None

            existing = (
                self.client.table("auction_properties")
                .select("*")
                .eq("auction_event_hash", record["auction_event_hash"])
                .limit(1)
                .execute()
            )
            if existing.data:
                existing_row = existing.data[0]
                patch = build_existing_row_patch(existing_row, record)
                res = (
                    self.client.table("auction_properties")
                    .update(patch)
                    .eq("auction_event_hash", record["auction_event_hash"])
                    .execute()
                )
                logger.info(
                    "Refreshed existing auction event %s (%d column(s) updated)",
                    record["auction_event_hash"][:12],
                    len(patch),
                )
                merged = {**existing_row, **patch}
                return res.data[0] if (res.data and len(res.data) > 0) else merged

            # New event: insert, but never overwrite a row that appeared concurrently.
            record["last_source_confirmed_at"] = datetime.now(timezone.utc).isoformat()
            res = (
                self.client.table("auction_properties")
                .upsert(record, on_conflict="auction_event_hash", ignore_duplicates=True)
                .execute()
            )
            logger.info("Inserted new auction event %s", record["auction_event_hash"][:12])
            return res.data[0] if (res.data and len(res.data) > 0) else record
        except Exception as e:
            logger.error("Failed to upsert auction event %s: %s", record["auction_event_hash"], e)
            raise e


class ScrapeRunTracker:
    """Tracks decoupled scrape execution lifecycle in Supabase `scrape_runs` table."""

    def __init__(
        self,
        db_client: AuctionDatabaseClient,
        run_id: Optional[str] = None,
        trigger_source: str = "cli",
        portal: str = "all",
        github_run_id: Optional[str] = None,
    ):
        self.db_client = db_client
        self.run_id = run_id
        self.trigger_source = trigger_source
        self.portal = portal
        self.github_run_id = github_run_id

    def start_run(self) -> Optional[str]:
        """Insert or transition scrape_runs row to 'running'."""
        if self.db_client.dry_run or not self.db_client.client:
            return self.run_id
        now_iso = datetime.now(timezone.utc).isoformat()
        try:
            if self.run_id:
                (
                    self.db_client.client.table("scrape_runs")
                    .update({
                        "status": "running",
                        "started_at": now_iso,
                        "github_run_id": self.github_run_id,
                    })
                    .eq("id", self.run_id)
                    .execute()
                )
                return self.run_id
            res = (
                self.db_client.client.table("scrape_runs")
                .insert({
                    "trigger_source": self.trigger_source,
                    "portal": self.portal,
                    "status": "running",
                    "started_at": now_iso,
                    "github_run_id": self.github_run_id,
                })
                .execute()
            )
            if res.data:
                self.run_id = res.data[0].get("id")
            return self.run_id
        except Exception as e:
            logger.warning("Could not record scrape_runs start: %s", e)
            return self.run_id

    def update_progress(
        self,
        listings_scraped: int = 0,
        listings_skipped: int = 0,
        source_results: Optional[Dict[str, Any]] = None,
    ) -> None:
        """Update live extraction counts and per-source progress while status is 'running'."""
        if self.db_client.dry_run or not self.db_client.client or not self.run_id:
            return
        try:
            (
                self.db_client.client.table("scrape_runs")
                .update({
                    "listings_scraped": listings_scraped,
                    "listings_skipped": listings_skipped,
                    "source_results": source_results or {},
                })
                .eq("id", self.run_id)
                .execute()
            )
        except Exception as e:
            logger.debug("Could not update scrape_runs progress: %s", e)

    def finish_run(
        self,
        status: str,
        listings_scraped: int = 0,
        listings_skipped: int = 0,
        source_results: Optional[Dict[str, Any]] = None,
        error_summary: Optional[str] = None,
    ) -> None:
        """Finalize scrape_runs row with status ('completed' or 'failed') and metrics."""
        if self.db_client.dry_run or not self.db_client.client or not self.run_id:
            return
        now_iso = datetime.now(timezone.utc).isoformat()
        try:
            (
                self.db_client.client.table("scrape_runs")
                .update({
                    "status": status,
                    "finished_at": now_iso,
                    "listings_scraped": listings_scraped,
                    "listings_skipped": listings_skipped,
                    "source_results": source_results or {},
                    "error_summary": error_summary,
                })
                .eq("id", self.run_id)
                .execute()
            )
        except Exception as e:
            logger.warning("Could not record scrape_runs finish: %s", e)


def _default_scrape_schedule() -> Dict[str, Any]:
    return {
        "id": "default",
        "enabled": True,
        "interval_hours": 8,
        "portal": "all",
        "last_scheduled_run_at": None,
    }


def get_scrape_schedule_from_client(client, dry_run: bool = False) -> Dict[str, Any]:
    """Fetch admin-configured scrape_settings row, falling back to defaults."""
    if dry_run or not client:
        return _default_scrape_schedule()
    try:
        res = client.table("scrape_settings").select("*").eq("id", "default").limit(1).execute()
        if res.data:
            return res.data[0]
    except Exception as e:
        logger.warning("Could not fetch scrape_settings: %s", e)
    return _default_scrape_schedule()


def is_scheduled_run_due(schedule: Dict[str, Any], now: Optional[datetime] = None) -> Tuple[bool, str]:
    """Determine if a scheduled run should execute based on admin-configured enabled & interval_hours."""
    if not schedule.get("enabled", True):
        return False, "Auto-scrape schedule is disabled by admin"

    interval_hours = int(schedule.get("interval_hours") or 8)
    last_run_str = schedule.get("last_scheduled_run_at")
    if not last_run_str:
        return True, "No previous scheduled run recorded"

    try:
        ref_now = now or datetime.now(timezone.utc)
        last_dt = datetime.fromisoformat(str(last_run_str).replace("Z", "+00:00"))
        if last_dt.tzinfo is None:
            last_dt = last_dt.replace(tzinfo=timezone.utc)
        elapsed_sec = (ref_now - last_dt).total_seconds()
        # Allow 5-minute tolerance for GitHub Actions cron jitter
        if elapsed_sec + 300 < interval_hours * 3600:
            remaining_min = int((interval_hours * 3600 - elapsed_sec) / 60)
            return False, f"Interval {interval_hours}h not elapsed ({remaining_min}m remaining)"
        return True, f"Interval {interval_hours}h elapsed"
    except Exception:
        return True, "Could not parse last_scheduled_run_at; running"


def mark_scheduled_run_on_client(client, dry_run: bool = False) -> None:
    """Update last_scheduled_run_at in scrape_settings after a scheduled run."""
    if dry_run or not client:
        return
    try:
        now_iso = datetime.now(timezone.utc).isoformat()
        client.table("scrape_settings").update({"last_scheduled_run_at": now_iso}).eq("id", "default").execute()
    except Exception as e:
        logger.warning("Could not update last_scheduled_run_at: %s", e)

