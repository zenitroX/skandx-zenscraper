"""
Direct PDF link crawler for bank foreclosure and auction notice tables.
Targets are loaded from `bank_targets.json` so new portals can be added via config.
"""

import json
import logging
import re
from pathlib import Path
from typing import Any, AsyncGenerator, Dict, List, Optional, Set
from urllib.parse import urljoin

from scrapers.base_scraper import BaseScraper, validate_public_http_url
from scrapers.site_guard import PortalAccessError

logger = logging.getLogger("auction_engine.scrapers.bank_crawler")

_TARGETS_PATH = Path(__file__).resolve().parent / "bank_targets.json"
_REQUIRED_TARGET_KEYS = {"key", "bank_name", "url"}


def load_bank_targets(config_path: Optional[Path] = None) -> List[Dict[str, str]]:
    """Load and validate bank portal targets from JSON configuration."""
    path = config_path or _TARGETS_PATH
    data = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(data, list) or not data:
        raise ValueError(f"Bank targets config at {path} must be a non-empty JSON list")
    for idx, entry in enumerate(data):
        if not isinstance(entry, dict) or not _REQUIRED_TARGET_KEYS.issubset(entry.keys()):
            raise ValueError(f"Bank target entry #{idx} missing required keys {_REQUIRED_TARGET_KEYS}")
    return data


DEFAULT_BANK_TARGETS: List[Dict[str, str]] = load_bank_targets()


def get_supported_bank_portals() -> List[str]:
    """Return all configured bank portal keys."""
    return [t["key"] for t in DEFAULT_BANK_TARGETS]


def filter_bank_targets(portal: str) -> List[Dict[str, str]]:
    """Return matching bank target(s) for a specific portal key, or all defaults."""
    supported = set(get_supported_bank_portals())
    if portal in supported:
        return [t for t in DEFAULT_BANK_TARGETS if t.get("key") == portal]
    return list(DEFAULT_BANK_TARGETS)


class BankNoticeCrawler(BaseScraper):
    """Configurable table & anchor scraper for direct bank foreclosure PDF links."""

    def __init__(
        self,
        targets: Optional[List[Dict[str, str]]] = None,
        existing_pdf_urls: Optional[Set[str]] = None,
        max_pdfs_per_target: int = 15,
        headless: Optional[bool] = None,
        tmp_dir: Optional[str] = None,
    ):
        super().__init__(headless=headless, tmp_dir=tmp_dir)
        self.targets = targets or DEFAULT_BANK_TARGETS
        self.existing_pdf_urls = existing_pdf_urls or set()
        self.max_pdfs_per_target = max_pdfs_per_target
        self.target_results: Dict[str, Dict[str, Any]] = {}

    async def scrape(self) -> AsyncGenerator[Dict[str, Any], None]:
        """
        Iterate over configured bank auction portals, locate anchor tags linking to PDFs,
        detect WAF/login blocks, skip already crawled URLs, download new files,
        and yield items for OCR extraction.
        """
        for target in self.targets:
            bank_name = target.get("bank_name", "Unknown Bank")
            portal_url = target["url"]
            target_key = target.get("key") or re.sub(r"[^a-z0-9]", "", bank_name.lower())
            pattern = target.get("link_pattern", r"(?:sarfaesi|auction|sale|notice).*\.pdf$")
            container = target.get("container_selector")
            wait_selector = target.get("wait_selector")
            anchor_selector = f"{container} a[href]" if container else "a[href]"

            self.target_results[target_key] = {
                "status": "completed",
                "scraped": 0,
                "http_status": None,
                "protection": [],
                "error": None,
            }

            try:
                validate_public_http_url(portal_url)
            except ValueError as exc:
                logger.warning("Skipping blocked portal URL %s (%s): %s", bank_name, portal_url, exc)
                self.target_results[target_key]["status"] = "failed"
                self.target_results[target_key]["error"] = str(exc)
                continue

            logger.info("Crawling %s auction portal at %s", bank_name, portal_url)
            page = await self.new_page()

            try:
                resp, _ = await self.goto_checked(
                    page,
                    portal_url,
                    portal_key=target_key,
                    wait_until="domcontentloaded",
                    timeout=35000,
                )
                self.target_results[target_key]["http_status"] = getattr(resp, "status", None)
                if wait_selector:
                    try:
                        await page.wait_for_selector(wait_selector, timeout=8000)
                    except Exception:
                        pass
                await self.polite_sleep(2.0, 3.0)

                anchors = await page.query_selector_all(anchor_selector)
                pdf_candidates = []

                for anchor in anchors:
                    href = await anchor.get_attribute("href")
                    text = (await anchor.inner_text() or "").strip()
                    if not href:
                        continue

                    full_url = urljoin(portal_url, href)
                    is_pdf = full_url.lower().endswith(".pdf") or ".pdf?" in full_url.lower() or ".pdf/" in full_url.lower()
                    matches_pattern = re.search(pattern, full_url, re.IGNORECASE) or (
                        re.search(r"(?:auction|sarfaesi|sale|notice)", text, re.IGNORECASE) and is_pdf
                    )

                    if is_pdf and matches_pattern:
                        pdf_candidates.append({"url": full_url, "link_text": text})

                logger.info("Found %d candidate PDF notice links on %s", len(pdf_candidates), bank_name)

                for cand in pdf_candidates[: self.max_pdfs_per_target]:
                    pdf_url = cand["url"]
                    if pdf_url in self.existing_pdf_urls:
                        logger.debug("Skipping already indexed PDF URL: %s", pdf_url)
                        continue

                    pdf_path = None
                    try:
                        pdf_path = await self.download_file(pdf_url, source_tag=target_key)
                    except Exception as e:
                        logger.warning("Error downloading notice from %s: %s", pdf_url, e)

                    if pdf_path:
                        self.target_results[target_key]["scraped"] += 1
                        yield {
                            "source": bank_name,
                            "target_key": target_key,
                            "portal_url": portal_url,
                            "link_text": cand["link_text"],
                            "pdf_url": pdf_url,
                            "pdf_path": str(pdf_path),
                        }

            except PortalAccessError as e:
                logger.warning("Portal access blocked for %s (%s): %s", bank_name, e.status, e.reason)
                self.target_results[target_key].update(
                    {
                        "status": e.status,
                        "http_status": e.http_status,
                        "protection": e.protection,
                        "error": e.reason,
                    }
                )
            except Exception as e:
                logger.warning("Failed crawling bank %s (%s): %s", bank_name, portal_url, e)
                self.target_results[target_key]["status"] = "failed"
                self.target_results[target_key]["error"] = str(e)
            finally:
                ctx = page.context
                await page.close()
                await ctx.close()
