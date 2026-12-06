"""
CLI and Cron entrypoint for Bank Auction Scraping & Multimodal OCR Microservice.
Supports folder ingestion, live portal scraping, and dry-run verification with Rich terminal UI.
"""

import argparse
import asyncio
import json
import logging
import os
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Dict, List, Optional, Set, Tuple

import httpx

# Ensure ingestion directory is always on python sys.path
_INGESTION_DIR = Path(__file__).resolve().parent
if str(_INGESTION_DIR) not in sys.path:
    sys.path.insert(0, str(_INGESTION_DIR))

from rich.console import Console
from rich.panel import Panel
from rich.progress import Progress, SpinnerColumn, TextColumn
from rich.table import Table

from config.settings import get_settings
from database.supabase_client import (
    AuctionDatabaseClient,
    ScrapeRunTracker,
    get_scrape_schedule_from_client,
    is_scheduled_run_due,
    mark_scheduled_run_on_client,
    prepare_auction_record,
)
from models.auction_schema import ExtractedAuctionProperty, NoticeExtractionBatch
from ocr_pipeline.opensource_extractor import OpenSourceAuctionExtractor
from ocr_pipeline.pdf_router import RoutePath, compress_image_bytes, route_document

console = Console()
logger = logging.getLogger("auction_engine")


def setup_logging(log_level: str = "INFO"):
    """Configure structured logging."""
    logging.basicConfig(
        level=getattr(logging, log_level.upper(), logging.INFO),
        format="%(asctime)s [%(levelname)s] %(name)s: %(message)s",
        datefmt="%Y-%m-%d %H:%M:%S",
    )


def render_properties_table(properties: List[ExtractedAuctionProperty], dry_run: bool = False):
    """Render extracted auction properties in a formatted Rich table."""
    table = Table(
        title=f"Extracted Auction Properties ({len(properties)} records) {'[DRY RUN]' if dry_run else ''}",
        show_header=True,
        header_style="bold cyan",
    )

    table.add_column("Bank / Branch", style="bold white", width=18)
    table.add_column("District & Locality", style="green", width=20)
    table.add_column("Survey Nos", style="yellow", width=16)
    table.add_column("Category", style="magenta", width=14)
    table.add_column("Possession", style="cyan", width=10)
    table.add_column("Reserve (INR)", justify="right", style="bold green", width=14)
    table.add_column("EMD (INR)", justify="right", style="dim", width=12)
    table.add_column("Auction Date", justify="center", width=12)
    table.add_column("Status", justify="center", width=18)

    for prop in properties:
        prepared = prepare_auction_record(prop, source_portal="CLI")
        status_str = prepared["review_status"]
        if status_str == "PUBLISHED":
            status_display = "[bold green]PUBLISHED[/bold green]"
        else:
            status_display = f"[bold red]NEEDS_REVIEW[/bold red]\n[dim]{prepared.get('review_notes') or ''}[/dim]"

        survey_display = ", ".join(prop.survey_numbers[:3])
        if len(prop.survey_numbers) > 3:
            survey_display += f" (+{len(prop.survey_numbers) - 3})"

        table.add_row(
            f"{prop.bank_name}\n[dim]{prop.branch_name or ''}[/dim]",
            f"{prop.district or 'Unknown'}\n[dim]{prop.village_or_locality}[/dim]",
            survey_display or "[dim]None[/dim]",
            prop.asset_category.value,
            prop.possession_type.value,
            f"₹{prop.reserve_price_inr:,}",
            f"₹{prop.emd_amount_inr:,}",
            (prop.auction_date or "TBD")[:10],
            status_display,
        )

    console.print(table)


IST = timezone(timedelta(hours=5, minutes=30))


def _is_upcoming_or_undated(auction_date_iso: Optional[str]) -> bool:
    """Keep upcoming auctions (>= today in IST) and undated notices (for manual review); skip expired ones."""
    if not auction_date_iso:
        return True
    try:
        today_str = datetime.now(IST).strftime("%Y-%m-%d")
        return auction_date_iso[:10] >= today_str
    except Exception:
        return True


def _download_portal_images(image_urls: List[str], max_images: int = 4) -> List[bytes]:
    """Download and compress portal property images (JPEG) with SSRF/size guards and pooled client."""
    from scrapers.base_scraper import MAX_IMAGE_BYTES, safe_download_bytes_sync

    compressed: List[bytes] = []
    with httpx.Client(timeout=10.0, follow_redirects=False) as client:
        for url in image_urls[:max_images]:
            if not url or not url.startswith("http"):
                continue
            try:
                raw = safe_download_bytes_sync(client, url, max_bytes=MAX_IMAGE_BYTES)
                if raw:
                    comp = compress_image_bytes(raw)
                    if comp:
                        compressed.append(comp)
            except Exception as exc:
                logger.debug("Skipping portal image %s: %s", url, exc)
    return compressed


def process_file(
    file_path: Path,
    extractor: OpenSourceAuctionExtractor,
    db_client: AuctionDatabaseClient,
    source_portal: str = "Folder Ingestion",
    source_pdf_url: Optional[str] = None,
    portal_image_urls: Optional[List[str]] = None,
    existing_hashes: Optional[Dict[str, str]] = None,
    existing_sha_set: Optional[Set[str]] = None,
    dry_run: bool = False,
) -> Tuple[List[ExtractedAuctionProperty], int]:
    """
    Two-tier notice processing:
      1. Route document (PyMuPDF digital text + embedded images first; OCR fallback only when scanned).
      2. Check-before-upload using content_sha256 / source_pdf_url.
      3. Filter for upcoming/undated Phase 1 auctions, upload compressed media to Storage, and upsert Postgres.
    Returns (extracted_properties, skipped_count).
    """
    console.print(f"\n[bold blue]Processing file:[/bold blue] {file_path.name}")
    canonical_source_url = source_pdf_url or str(file_path.name)

    # 1. Tier-1 / Tier-2 routing
    routed = route_document(file_path)
    console.print(
        f"  Route: [bold]{routed.route.value}[/bold] (MIME: {routed.mime_type}, Pages: {routed.page_count})"
    )
    console.print(f"  Reason: [dim]{routed.reason}[/dim]")

    # 2. Check-before-upload deduplication
    if db_client.is_document_unchanged(
        canonical_source_url, routed.content_sha256, existing_hashes, existing_sha_set
    ):
        logger.info("Skipping unchanged document %s (sha256=%s)", canonical_source_url, (routed.content_sha256 or "")[:12])
        console.print(f"  [dim]Skipped unchanged notice ({canonical_source_url})[/dim]")
        return [], 1

    # 3. Extract structured properties (OCR runs only if routed to MULTIMODAL_VISION)
    console.print("  [cyan]Extracting SARFAESI properties via OpenSourceAuctionExtractor...[/cyan]")
    batch: NoticeExtractionBatch = extractor.extract(routed)

    upcoming_props = [p for p in batch.properties if _is_upcoming_or_undated(p.auction_date)]
    skipped_past = len(batch.properties) - len(upcoming_props)
    console.print(
        f"  Extracted [bold green]{len(upcoming_props)}[/bold green] upcoming/review record(s)"
        + (f" ([dim]{skipped_past} past-dated skipped[/dim])" if skipped_past else "")
    )

    if not upcoming_props:
        return [], skipped_past

    # 4. Upload PDF & compressed images to Supabase Storage (if live), storing only public URLs
    all_image_bytes = list(routed.extracted_images)
    if portal_image_urls and not dry_run:
        all_image_bytes.extend(_download_portal_images(portal_image_urls))

    notice_storage_url, uploaded_image_urls = db_client.upload_notice_and_images(
        pdf_bytes=None if (routed.mime_type or "").startswith("image/") else routed.file_bytes,
        pdf_sha256=routed.content_sha256,
        image_bytes_list=all_image_bytes,
    )

    # 5. Upsert or dry-run
    for prop in upcoming_props:
        record = db_client.upsert_property(
            property_data=prop,
            source_portal=source_portal,
            source_pdf_url=canonical_source_url,
            content_sha256=routed.content_sha256,
            notice_pdf_url=notice_storage_url or canonical_source_url,
            image_urls=uploaded_image_urls or portal_image_urls or [],
        )
        if not dry_run and record:
            console.print(
                f"  [bold green]✓ Upserted to Supabase[/bold green] "
                f"(Event: [cyan]{record.get('auction_event_hash', '')[:12]}[/cyan], "
                f"Status: [yellow]{record.get('review_status', 'NEEDS_MANUAL_REVIEW')}[/yellow])"
            )

    if existing_hashes is not None and routed.content_sha256:
        existing_hashes[canonical_source_url] = routed.content_sha256
    if existing_sha_set is not None and routed.content_sha256:
        existing_sha_set.add(routed.content_sha256)

    return upcoming_props, skipped_past


def run_folder_mode(
    input_dir: Path,
    extractor: OpenSourceAuctionExtractor,
    db_client: AuctionDatabaseClient,
    dry_run: bool = False,
):
    """Scan and process all PDFs and newspaper images in a local folder."""
    if not input_dir.exists() or not input_dir.is_dir():
        console.print(f"[bold red]Error:[/bold red] Folder '{input_dir}' does not exist.")
        return

    # Find supported files
    supported_extensions = (".pdf", ".jpg", ".jpeg", ".png", ".webp")
    files = [
        f for f in input_dir.iterdir()
        if f.is_file() and f.suffix.lower() in supported_extensions
    ]

    if not files:
        console.print(f"[yellow]No supported files found in '{input_dir}'. Supported: {supported_extensions}[/yellow]")
        return

    console.print(
        Panel(
            f"Found [bold cyan]{len(files)}[/bold cyan] notice document(s) in [bold]{input_dir}[/bold]\n"
            f"Mode: {'[bold yellow]DRY RUN (No DB Writes)[/bold yellow]' if dry_run else '[bold green]LIVE SUPABASE INGESTION[/bold green]'}",
            title="Folder Ingestion",
            border_style="cyan",
        )
    )

    existing_hashes = db_client.get_existing_document_hashes()
    existing_sha_set = {h for h in existing_hashes.values() if h}
    all_extracted: List[ExtractedAuctionProperty] = []
    for file_path in files:
        try:
            extracted, _ = process_file(
                file_path=file_path,
                extractor=extractor,
                db_client=db_client,
                source_portal=f"Local Folder ({input_dir.name})",
                existing_hashes=existing_hashes,
                existing_sha_set=existing_sha_set,
                dry_run=dry_run,
            )
            all_extracted.extend(extracted)
        except Exception as e:
            console.print(f"[bold red]Failed processing {file_path.name}:[/bold red] {e}")
            logger.exception("Error processing %s", file_path)

    if all_extracted:
        render_properties_table(all_extracted, dry_run=dry_run)
        if dry_run:
            console.print("\n[bold]Raw Extracted JSON Sample (First Property):[/bold]")
            sample_json = all_extracted[0].model_dump(mode="json")
            console.print_json(json.dumps(sample_json, indent=2))


async def run_scrape_mode(
    extractor: OpenSourceAuctionExtractor,
    db_client: AuctionDatabaseClient,
    portal: str = "all",
    dry_run: bool = False,
    run_id: Optional[str] = None,
    trigger_source: str = "cli",
    github_run_id: Optional[str] = None,
) -> Dict[str, Any]:
    """Run Playwright scrapers with per-source error isolation and `scrape_runs` status tracking."""
    from scrapers.baanknet_scraper import BaanknetScraper
    from scrapers.bank_notice_crawler import BankNoticeCrawler, filter_bank_targets, get_supported_bank_portals
    from scrapers.site_guard import PortalAccessError

    if trigger_source == "schedule" and not dry_run:
        schedule = get_scrape_schedule_from_client(db_client.client, dry_run=dry_run)
        due, reason = is_scheduled_run_due(schedule)
        if not due:
            logger.info("Skipping scheduled run: %s", reason)
            console.print(f"[yellow]Scheduled scrape skipped:[/yellow] {reason}")
            return {"status": "skipped", "reason": reason, "listings_scraped": 0, "listings_skipped": 0}
        if portal == "all" and schedule.get("portal"):
            portal = schedule["portal"]

    tracker = ScrapeRunTracker(
        db_client=db_client,
        run_id=run_id,
        trigger_source=trigger_source,
        portal=portal,
        github_run_id=github_run_id or os.getenv("GITHUB_RUN_ID"),
    )
    tracker.start_run()

    console.print(
        Panel(
            f"Starting Bank Auction Scraping Pipeline (Target: [bold cyan]{portal}[/bold cyan])\n"
            f"Mode: {'[bold yellow]DRY RUN[/bold yellow]' if dry_run else '[bold green]LIVE INGESTION[/bold green]'}"
            + (f"\nRun ID: [dim]{tracker.run_id}[/dim]" if tracker.run_id else ""),
            title="Live Web Scraping",
            border_style="magenta",
        )
    )

    existing_hashes = db_client.get_existing_document_hashes()
    existing_sha_set = {h for h in existing_hashes.values() if h}
    existing_urls = {u for u, h in existing_hashes.items() if h}
    all_extracted: List[ExtractedAuctionProperty] = []
    total_skipped = 0
    source_results: Dict[str, Any] = {}
    errors: List[str] = []

    def _sync_progress(source_key: str, stats: Dict[str, Any], force: bool = False) -> None:
        if force or (stats["scraped"] + stats["skipped"]) % 5 == 0:
            source_results[source_key] = dict(stats)
            tracker.update_progress(
                listings_scraped=len(all_extracted),
                listings_skipped=total_skipped,
                source_results=source_results,
            )

    # 1. Scrape Baanknet if selected (isolated error boundary)
    if portal in ("baanknet", "all"):
        console.print("\n[bold cyan]=== Scraping Baanknet / IBAPI Portal ===[/bold cyan]")
        src_stats = {"status": "completed", "scraped": 0, "skipped": 0, "error": None}
        try:
            async with BaanknetScraper(existing_pdf_urls=existing_urls) as baanknet:
                async for item in baanknet.scrape():
                    pdf_path = item.get("pdf_path")
                    structured = item.get("structured_property")
                    source_url = item.get("pdf_url")
                    if pdf_path and Path(pdf_path).exists():
                        try:
                            extracted, skipped = process_file(
                                file_path=Path(pdf_path),
                                extractor=extractor,
                                db_client=db_client,
                                source_portal="Baanknet",
                                source_pdf_url=source_url,
                                portal_image_urls=item.get("images") or [],
                                existing_hashes=existing_hashes,
                                existing_sha_set=existing_sha_set,
                                dry_run=dry_run,
                            )
                            all_extracted.extend(extracted)
                            src_stats["scraped"] += len(extracted)
                            src_stats["skipped"] += skipped
                            total_skipped += skipped
                            _sync_progress("baanknet", src_stats)
                        except Exception as item_exc:
                            logger.warning("Baanknet item failed (%s): %s", source_url, item_exc)
                    elif structured:
                        try:
                            prop = ExtractedAuctionProperty.model_validate(structured)
                            if not _is_upcoming_or_undated(prop.auction_date):
                                src_stats["skipped"] += 1
                                total_skipped += 1
                                continue
                            dedup_url = (
                                source_url
                                if source_url and source_url != "https://baanknet.com/property-listing"
                                else f"baanknet://{prop.bank_name}/{prop.district or 'unknown'}/{'-'.join(prop.survey_numbers)}/{prop.reserve_price_inr}"
                            )
                            if dedup_url in existing_hashes:
                                src_stats["skipped"] += 1
                                total_skipped += 1
                                continue
                            uploaded_imgs: List[str] = []
                            if item.get("images") and not dry_run:
                                img_bytes = _download_portal_images(item["images"])
                                _, uploaded_imgs = db_client.upload_notice_and_images(image_bytes_list=img_bytes)
                            db_client.upsert_property(
                                property_data=prop,
                                source_portal="Baanknet",
                                source_pdf_url=dedup_url,
                                image_urls=uploaded_imgs or item.get("images") or [],
                            )
                            existing_hashes[dedup_url] = ""
                            all_extracted.append(prop)
                            src_stats["scraped"] += 1
                            _sync_progress("baanknet", src_stats)
                        except Exception as item_exc:
                            logger.warning("Baanknet structured item failed (%s): %s", source_url, item_exc)
        except PortalAccessError as e:
            src_stats["status"] = e.status
            src_stats["http_status"] = e.http_status
            src_stats["protection"] = e.protection
            src_stats["error"] = e.reason
            errors.append(f"baanknet ({e.status}): {e.reason}")
            logger.warning("Baanknet blocked (%s): %s", e.status, e.reason)
        except Exception as e:
            src_stats["status"] = "failed"
            src_stats["error"] = str(e)
            errors.append(f"baanknet: {e}")
            logger.exception("Baanknet scraper error")
            console.print(f"[bold red]Baanknet scraper error:[/bold red] {e}")
        _sync_progress("baanknet", src_stats, force=True)

    # 2. Scrape Bank Notice Foreclosure Tables if selected (isolated error boundary)
    if portal in (*get_supported_bank_portals(), "banks", "all"):
        console.print("\n[bold cyan]=== Scraping Bank Foreclosure Tables ===[/bold cyan]")
        src_stats = {"status": "completed", "scraped": 0, "skipped": 0, "error": None}
        try:
            async with BankNoticeCrawler(
                targets=filter_bank_targets(portal),
                existing_pdf_urls=existing_urls,
            ) as crawler:
                async for item in crawler.scrape():
                    pdf_path = item.get("pdf_path")
                    if pdf_path and Path(pdf_path).exists():
                        try:
                            extracted, skipped = process_file(
                                file_path=Path(pdf_path),
                                extractor=extractor,
                                db_client=db_client,
                                source_portal=item.get("source", "Bank Table"),
                                source_pdf_url=item.get("pdf_url"),
                                existing_hashes=existing_hashes,
                                existing_sha_set=existing_sha_set,
                                dry_run=dry_run,
                            )
                            all_extracted.extend(extracted)
                            src_stats["scraped"] += len(extracted)
                            src_stats["skipped"] += skipped
                            total_skipped += skipped
                            _sync_progress("bank_crawler", src_stats)
                        except Exception as item_exc:
                            logger.warning("Bank notice item failed (%s): %s", item.get("pdf_url"), item_exc)
                if crawler.target_results:
                    src_stats["targets"] = crawler.target_results
                    target_statuses = [t.get("status") for t in crawler.target_results.values()]
                    if target_statuses and all(s in ("blocked", "login_required", "failed") for s in target_statuses):
                        src_stats["status"] = target_statuses[0] if len(set(target_statuses)) == 1 else "blocked"
                        target_errs = [f"{k}: {v.get('error')}" for k, v in crawler.target_results.items() if v.get("error")]
                        src_stats["error"] = "; ".join(target_errs) or None
                        if src_stats["error"]:
                            errors.append(f"bank_crawler: {src_stats['error']}")
        except Exception as e:
            src_stats["status"] = "failed"
            src_stats["error"] = str(e)
            errors.append(f"bank_crawler: {e}")
            logger.exception("Bank crawler error")
            console.print(f"[bold red]Bank crawler error:[/bold red] {e}")
        _sync_progress("bank_crawler", src_stats, force=True)

    all_failed = bool(source_results) and all(
        s.get("status") in ("failed", "blocked", "login_required") for s in source_results.values()
    )
    final_status = "failed" if all_failed else "completed"
    error_summary = "; ".join(errors) if errors else None

    tracker.finish_run(
        status=final_status,
        listings_scraped=len(all_extracted),
        listings_skipped=total_skipped,
        source_results=source_results,
        error_summary=error_summary,
    )
    if trigger_source == "schedule" and final_status == "completed":
        mark_scheduled_run_on_client(db_client.client, dry_run=dry_run)

    if all_extracted:
        render_properties_table(all_extracted, dry_run=dry_run)

    return {
        "run_id": tracker.run_id,
        "status": final_status,
        "listings_scraped": len(all_extracted),
        "listings_skipped": total_skipped,
        "source_results": source_results,
        "error_summary": error_summary,
    }


def main():
    """CLI argument parsing and execution."""
    parser = argparse.ArgumentParser(
        description="Bank Auction Scraping & Multimodal OCR Microservice (SARFAESI Ingestion Engine)"
    )
    parser.add_argument(
        "--mode",
        choices=["scrape", "folder"],
        default=None,
        help="Operation mode: 'scrape' to crawl web portals, 'folder' to ingest local notices",
    )
    parser.add_argument(
        "--input-dir",
        type=str,
        default=None,
        help="Path to directory containing local PDF notices or newspaper images",
    )
    parser.add_argument(
        "--scrape-all",
        action="store_true",
        help="Trigger scraping across all supported bank auction portals",
    )
    from scrapers.bank_notice_crawler import get_supported_bank_portals

    parser.add_argument(
        "--portal",
        type=str,
        default="all",
        choices=["all", "baanknet", "banks", *get_supported_bank_portals()],
        help="Target auction portal to scrape",
    )
    parser.add_argument(
        "--dry-run",
        action="store_true",
        help="Extract and validate records without committing writes to Supabase",
    )
    parser.add_argument(
        "--run-id",
        type=str,
        default=None,
        help="Optional pre-created scrape_runs UUID/ID from Admin trigger",
    )
    parser.add_argument(
        "--trigger-source",
        type=str,
        default="cli",
        help="Origin of run (schedule, workflow_dispatch, admin_api, cli)",
    )
    parser.add_argument(
        "--github-run-id",
        type=str,
        default=None,
        help="Optional GitHub Actions run ID",
    )

    args = parser.parse_args()
    settings = get_settings()
    setup_logging(settings.log_level)

    # Determine mode
    mode = args.mode
    if args.scrape_all:
        mode = "scrape"
    elif args.input_dir:
        mode = "folder"
    elif not mode:
        mode = "folder"  # Default if no arguments

    extractor = OpenSourceAuctionExtractor()
    db_client = AuctionDatabaseClient(dry_run=args.dry_run)

    if mode == "folder":
        input_folder = Path(args.input_dir or "./sample_notices")
        run_folder_mode(input_folder, extractor, db_client, dry_run=args.dry_run)
    elif mode == "scrape":
        asyncio.run(
            run_scrape_mode(
                extractor,
                db_client,
                portal=args.portal,
                dry_run=args.dry_run,
                run_id=args.run_id,
                trigger_source=args.trigger_source,
                github_run_id=args.github_run_id,
            )
        )


if __name__ == "__main__":
    main()

