"""
Baanknet / IBAPI portal scraper.
Navigates to https://baanknet.com/property-listing, selects the target state filter,
intercepts the `api/v1/property/detail/property-filter` JSON responses, extracts
structured property records + CDN photos + notice PDF URLs, and yields items for
ingestion into Supabase Storage and Postgres.
"""

import hashlib
import json
import logging
import re
from typing import Any, AsyncGenerator, Dict, List, Optional
from scrapers.base_scraper import BaseScraper
from scrapers.site_guard import PortalAccessError, inspect_xhr_status

logger = logging.getLogger("auction_engine.scrapers.baanknet")

BAANKNET_LISTING_URL = "https://baanknet.com/property-listing"
BAANKNET_CDN_BASE = "https://cdn.baanknet.com/"


class BaanknetScraper(BaseScraper):
    """XHR / Fetch JSON interceptor and PDF/image fetcher for Baanknet auctions."""

    def __init__(
        self,
        target_state: str = "Tamil Nadu",
        max_pages: int = 5,
        existing_pdf_urls: Optional[set] = None,
        headless: Optional[bool] = None,
        tmp_dir: Optional[str] = None,
    ):
        super().__init__(headless=headless, tmp_dir=tmp_dir)
        self.target_state = target_state
        self.max_pages = max_pages
        self.existing_pdf_urls = existing_pdf_urls or set()
        self.intercepted_records: List[Dict[str, Any]] = []
        self._seen_ids: set = set()
        self._filter_event = None
        self._xhr_block: Optional[Dict[str, Any]] = None

    async def _handle_response(self, response):
        """Intercept and parse `property-filter` JSON responses containing `_source` hits."""
        try:
            url = response.url
            if any(term in url.lower() for term in ("property-filter", "property/detail", "property/list")):
                xhr_block = inspect_xhr_status(getattr(response, "status", None), url)
                if xhr_block:
                    self._xhr_block = xhr_block
                    if self._filter_event is not None:
                        self._filter_event.set()
                    return

            content_type = response.headers.get("content-type", "")

            if "application/json" in content_type and any(
                term in url.lower() for term in ("property-filter", "property/detail", "property/list", "search", "auction")
            ):
                text_body = await response.text()
                data = json.loads(text_body)

                # Unwrap Baanknet Elasticsearch payload: data.data.data[*]._source
                items: List[Dict[str, Any]] = []
                if isinstance(data, list):
                    items = data
                elif isinstance(data, dict):
                    outer = data.get("data")
                    if isinstance(outer, dict) and isinstance(outer.get("data"), list):
                        items = outer["data"]
                    elif isinstance(outer, list):
                        items = outer
                    else:
                        for key in ("properties", "listings", "results", "content"):
                            if isinstance(data.get(key), list):
                                items = data[key]
                                break

                added = 0
                for raw_item in items:
                    if not isinstance(raw_item, dict):
                        continue
                    item = raw_item.get("_source") if isinstance(raw_item.get("_source"), dict) else raw_item
                    item_state = str(item.get("state") or item.get("stateName") or "").lower()
                    if item_state and self.target_state.lower() not in item_state:
                        continue
                    uid = str(item.get("propertyDetailId") or item.get("propertyUniqueId") or item.get("id") or "")
                    if uid and uid in self._seen_ids:
                        continue
                    if uid:
                        self._seen_ids.add(uid)
                    self.intercepted_records.append(item)
                    added += 1

                if added > 0 and self._filter_event is not None:
                    self._filter_event.set()
                logger.debug("Intercepted %d Baanknet records from %s", added, url)

        except Exception as e:
            logger.debug("Error while inspecting network response: %s", e)

    @staticmethod
    def _extract_images(item: Dict[str, Any]) -> List[str]:
        images: List[str] = []
        for key in ("photos", "images", "propertyImages", "photoUrls", "imageUrls", "property_photos", "media"):
            val = item.get(key)
            if isinstance(val, list):
                for v in val:
                    if isinstance(v, str) and v.strip():
                        images.append(v if v.startswith("http") else f"{BAANKNET_CDN_BASE}{v.lstrip('/')}")
                    elif isinstance(v, dict):
                        url = v.get("url") or v.get("src") or v.get("imageUrl") or v.get("path")
                        if url and isinstance(url, str):
                            images.append(url if url.startswith("http") else f"{BAANKNET_CDN_BASE}{url.lstrip('/')}")
        for key in ("displayImage", "image", "imageUrl", "photo", "photoUrl", "thumbnail", "thumbnailUrl", "mainImage"):
            val = item.get(key)
            if isinstance(val, str) and val.strip():
                images.append(val if val.startswith("http") else f"{BAANKNET_CDN_BASE}{val.lstrip('/')}")
        seen = set()
        return [img for img in images if not (img in seen or seen.add(img))]

    @staticmethod
    def _parse_int_amount(val: Any) -> Optional[int]:
        if val is None or val == "":
            return None
        try:
            return int(float(str(val).replace(",", "").strip()))
        except (ValueError, TypeError):
            return None

    @staticmethod
    def _to_ist_iso(dt_val: Any) -> Optional[str]:
        if not dt_val or not isinstance(dt_val, str) or len(dt_val.strip()) < 10:
            return None
        s = dt_val.strip()
        if s.endswith("Z") or "+" in s[10:] or (len(s) > 19 and "-" in s[19:]):
            return s
        return f"{s[:19]}+05:30"

    @staticmethod
    def _item_detail_url(item: Dict[str, Any]) -> str:
        detail_id = item.get("propertyDetailId")
        if detail_id:
            return f"https://baanknet.com/property-detail/{detail_id}"
        fallback_id = item.get("propertyUniqueId") or item.get("id") or hashlib.sha256(
            json.dumps(item, sort_keys=True, default=str).encode("utf-8")
        ).hexdigest()[:12]
        return f"{BAANKNET_LISTING_URL}#{fallback_id}"

    @classmethod
    def _map_structured_record(cls, item: Dict[str, Any], images: List[str]) -> Optional[Dict[str, Any]]:
        """Map a Baanknet Elasticsearch `_source` hit into ExtractedAuctionProperty-compatible fields."""
        price = item.get("auctionPrice") or item.get("propertyPrice") or item.get("reservePrice")
        reserve_inr = cls._parse_int_amount(price)
        if not reserve_inr or reserve_inr <= 0:
            return None
        emd_inr = cls._parse_int_amount(item.get("emdAmount")) or round(reserve_inr * 0.1)

        prop_type_raw = str(item.get("propertyType") or "").lower()
        sub_type_raw = str(item.get("propertySubType") or "").lower()
        combined_type = f"{prop_type_raw} {sub_type_raw}"
        if "flat" in combined_type or "apartment" in combined_type:
            category = "FLAT_APARTMENT"
        elif "house" in combined_type or "villa" in combined_type or "residential" in combined_type:
            category = "HOUSE_VILLA"
        elif "commercial" in combined_type or "shop" in combined_type or "office" in combined_type:
            category = "COMMERCIAL"
        elif "industrial" in combined_type or "factory" in combined_type or "machinery" in combined_type:
            category = "INDUSTRIAL"
        elif "agri" in combined_type:
            category = "AGRICULTURAL"
        else:
            category = "LAND_PLOT"

        poss_raw = str(item.get("propertyPossessionType") or "").lower()
        possession = "SYMBOLIC" if "symbolic" in poss_raw else ("PHYSICAL" if "physical" in poss_raw else "UNKNOWN")

        address_text = str(item.get("borrowerAddress") or item.get("propertyHeading") or "")
        surveys = re.findall(
            r"(?:S\.?\s*F\.?\s*No\.?|Survey\s*No\.?|S\.?\s*No\.?|R\.?\s*S\.?\s*No\.?)\s*[:\-]?\s*([0-9]+(?:/[0-9A-Za-z]+)*)",
            address_text,
            flags=re.IGNORECASE,
        )
        if not surveys and item.get("propertyUniqueId"):
            surveys = [str(item["propertyUniqueId"])]

        area_val = item.get("builtUpArea") or item.get("area") or 0
        area_unit = item.get("measurementAbb") or "sq feet"
        area_desc = f"{area_val} {area_unit}" if area_val else (item.get("propertyHeading") or "See Baanknet listing")

        auction_dt = cls._to_ist_iso(item.get("auctionStartTime"))
        detail_url = cls._item_detail_url(item)
        raw_district = item.get("districtName") or item.get("cityName")
        district = str(raw_district).strip() if raw_district and str(raw_district).strip() else None

        return {
            "bank_name": str(item.get("bankName") or "Public Sector Bank").strip(),
            "branch_name": item.get("departmentName") or item.get("regionalOfficeName"),
            "borrower_name": item.get("borrowerName"),
            "asset_category": category,
            "possession_type": possession,
            "survey_numbers": surveys,
            "village_or_locality": str(item.get("locality") or item.get("cityName") or item.get("districtName") or "Unknown").strip(),
            "district": district,
            "state": str(item.get("stateName") or "Tamil Nadu").strip(),
            "pincode": str(item.get("pincode") or "") or None,
            "area_description": area_desc,
            "reserve_price_inr": reserve_inr,
            "emd_amount_inr": emd_inr,
            "emd_last_date": cls._to_ist_iso(item.get("emdEndTime")),
            "auction_date": auction_dt,
            "authorized_officer_name": item.get("inspectionName"),
            "contact_phone": str(item.get("inspectionMobileNo") or "") or None,
            "bidding_portal_url": detail_url,
            "images": images,
        }

    async def scrape(self) -> AsyncGenerator[Dict[str, Any], None]:
        """
        Execute Baanknet scrape:
          1. Launch page with `property-filter` response interceptor.
          2. Navigate to property listing URL (`domcontentloaded`).
          3. Click `button[name="state"]` and select `self.target_state`.
          4. Paginate through listing pages.
          5. Yield each record with structured metadata, images, and optional PDF path.
        """
        import asyncio
        self._filter_event = asyncio.Event()
        page = await self.new_page()

        try:
            page.on("response", self._handle_response)

            logger.info("Navigating to %s", BAANKNET_LISTING_URL)
            await self.goto_checked(
                page,
                BAANKNET_LISTING_URL,
                portal_key="baanknet",
                wait_until="domcontentloaded",
                timeout=45000,
            )
            await self.polite_sleep(3.0, 4.5)

            # Select target state in Baanknet's custom dropdown (`button[name="state"]`)
            try:
                state_btn = await page.query_selector('button[name="state"]')
                if state_btn:
                    self._filter_event.clear()
                    await state_btn.click()
                    await self.polite_sleep(0.8, 1.2)
                    state_opt = await page.query_selector(f"text={self.target_state}")
                    if state_opt:
                        await state_opt.click()
                        try:
                            await asyncio.wait_for(self._filter_event.wait(), timeout=8.0)
                        except asyncio.TimeoutError:
                            pass
                        await self.polite_sleep(1.5, 2.5)
            except Exception as e:
                logger.debug("State selector interaction skipped: %s", e)

            # Paginate through listing pages
            for current_page in range(1, self.max_pages + 1):
                logger.info("Processing Baanknet page %d of %d (records so far: %d)", current_page, self.max_pages, len(self.intercepted_records))
                await self.polite_sleep(1.0, 2.0)

                next_btn = await page.query_selector(
                    "button:has-text('Next'), a:has-text('Next'), [aria-label='Go to next page'], [aria-label='Next page']"
                )
                if not next_btn or not await next_btn.is_enabled():
                    logger.info("No further pagination buttons found on Baanknet.")
                    break

                self._filter_event.clear()
                await next_btn.click()
                try:
                    await asyncio.wait_for(self._filter_event.wait(), timeout=8.0)
                except asyncio.TimeoutError:
                    break

        except PortalAccessError:
            raise
        except Exception as e:
            logger.warning("Baanknet navigation encountered an error: %s", e)
        finally:
            ctx = page.context
            await page.close()
            await ctx.close()

        if not self.intercepted_records and self._xhr_block:
            raise PortalAccessError(
                portal_key="baanknet",
                status="blocked",
                reason=self._xhr_block["reason"],
                http_status=self._xhr_block["status"],
            )

        logger.info("Total Baanknet property records intercepted: %d", len(self.intercepted_records))
        for item in self.intercepted_records:
            clean_images = self._extract_images(item)
            detail_url = self._item_detail_url(item)

            pdf_url = (
                item.get("noticeUrl")
                or item.get("pdfUrl")
                or item.get("saleNoticeUrl")
                or item.get("documentUrl")
                or item.get("attachment")
            )

            pdf_path = None
            if pdf_url and isinstance(pdf_url, str) and pdf_url.startswith("http"):
                if pdf_url in self.existing_pdf_urls:
                    logger.debug("Skipping already indexed Baanknet PDF URL: %s", pdf_url)
                    continue
                try:
                    pdf_path = await self.download_file(pdf_url, source_tag="baanknet")
                except Exception as e:
                    logger.warning("Failed downloading PDF for Baanknet item %s: %s", pdf_url, e)

            structured = self._map_structured_record(item, clean_images)
            yield {
                "source": "baanknet",
                "pdf_url": pdf_url or detail_url,
                "pdf_path": str(pdf_path) if pdf_path else None,
                "images": clean_images,
                "structured_property": structured,
                "raw_item": item,
            }
