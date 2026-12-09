"""Discover public document links and turn notices into SKANDX candidate rows."""

import asyncio
import hashlib
import re
import time
import urllib.request
from datetime import date
from io import BytesIO
from urllib.parse import unquote, urlsplit

import pymupdf

from .browser import ScrapeError
from .notice_parser.extractor import OpenSourceAuctionExtractor
from .notice_parser.pdf_router import route_document
from .schemas import _is_private_host

MAX_BYTES = 10 * 1024 * 1024
MAX_PAGES = 10
IMAGE_TYPES = {"image/jpeg", "image/png", "image/webp", "image/tiff"}
NOTICE_WORDS = re.compile(r"auction|sarfaesi|sale|notice|tender", re.I)
DOCUMENT_PDF_PATH = re.compile(
    r"^/documents/\d+/\d+/[^/]+\.pdf/[0-9a-f-]{36}/?$", re.IGNORECASE
)
BAANKNET_DOCUMENT_PATH = re.compile(
    r"/Production/Application-Documents/Generic-Instance/Property/Documents/"
    r"\d{4}/\d{2}/\d{2}/\d+/\d+\.pdf",
    re.IGNORECASE,
)


def _validate_url(url: str, host: str) -> None:
    parsed = urlsplit(url)
    baanknet_document = (
        host == "baanknet.com"
        and parsed.hostname == "cdn.baanknet.com"
        and BAANKNET_DOCUMENT_PATH.fullmatch(parsed.path)
    )
    if (parsed.scheme != "https" or not host or parsed.port not in (443, None)
            or parsed.username is not None or parsed.password is not None
            or _is_private_host(host) or (parsed.hostname != host and not baanknet_document)):
        raise ValueError("The notice link must use the source's public HTTPS host or its supported document CDN.")


class _NoticeRedirect(urllib.request.HTTPRedirectHandler):
    def __init__(self, host: str):
        self.host = host

    def redirect_request(self, req, fp, code, msg, headers, newurl):
        _validate_url(newurl, self.host)
        return super().redirect_request(req, fp, code, msg, headers, newurl)


def _fetch_document(url: str, host: str) -> tuple[bytes, str]:
    _validate_url(url, host)
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}), _NoticeRedirect(host))
    deadline = time.monotonic() + 20
    with opener.open(url, timeout=8) as response:
        mime = response.headers.get_content_type()
        data = bytearray()
        while chunk := response.read1(64 * 1024):
            data.extend(chunk)
            if len(data) > MAX_BYTES:
                raise ValueError("The document exceeded the 10 MiB download limit.")
            if time.monotonic() > deadline:
                raise ValueError("The document exceeded the download time limit.")
    if data.startswith(b"%PDF-"):
        return bytes(data), "application/pdf"
    if mime not in IMAGE_TYPES:
        raise ValueError("The link did not return a PDF or supported image.")
    return bytes(data), mime


def _candidate(data: bytes, mime: str, url: str, title: str) -> tuple[dict, str | None]:
    row = {
        "auction_id": f"notice-{hashlib.sha256(data).hexdigest()}",
        "property_title": (title or "Bank auction notice")[:240],
        "source_listing_url": url,
    }
    if mime == "application/pdf":
        row["source_pdf_url"] = url
        with pymupdf.open(stream=data, filetype="pdf") as doc:
            if doc.needs_pass:
                raise ValueError("The PDF is encrypted.")
            if len(doc) > MAX_PAGES:
                return row, f"The PDF has {len(doc)} pages and exceeds the {MAX_PAGES}-page extraction limit. Review the original notice."
            if any(page.rect.width * page.rect.height > 1_000_000 for page in doc):
                return row, "The PDF exceeds the supported page dimensions. Review the original notice."
    else:
        from PIL import Image

        with Image.open(BytesIO(data)) as image:
            if image.width * image.height > 16_000_000 or getattr(image, 'n_frames', 1) > 1:
                raise ValueError("The image exceeds the notice dimensions or has multiple frames.")
            image.verify()
    routed = route_document(data, mime_type=mime)
    try:
        batch = OpenSourceAuctionExtractor().extract(routed, require_source_values=True)
    except ValueError as exc:
        return row, str(exc)
    if not batch.properties:
        return row, "No property details could be read. Open the original notice and complete the draft."

    prop = batch.properties[0]
    row.update(
        bank_name=prop.bank_name,
        district=prop.district,
        village_or_locality=prop.village_or_locality,
        reserve_price_inr=prop.reserve_price_inr,
        emd_amount_inr=prop.emd_amount_inr,
        asset_reference=", ".join(prop.survey_numbers),
        auction_date=prop.auction_date,
    )
    narrative_dates = re.findall(
        r"\b(?:basis|will\s+be\s+sold)\s+on\s+(\d{1,2})[./-](\d{1,2})[./-](\d{4})\b",
        routed.text_content or "", re.I,
    )
    for day, month, year in narrative_dates:
        try:
            narrative_date = date(int(year), int(month), int(day)).isoformat()
        except ValueError:
            continue
        if narrative_date != prop.auction_date[:10]:
            row["auction_date_note"] = (
                f"The auction table gives {prop.auction_date[:10]}. The notice text gives "
                f"{narrative_date}. Confirm the date with the bank before publication."
            )
            return row, row["auction_date_note"]
    return row, None


async def collect_notices(page_url, detail, links, warnings, progress, *, batch=None):
    checked, failed = batch["history"] if batch is not None else (set(), {})
    host = urlsplit(page_url).hostname
    targets = {}
    for link in links:
        url = link.get(detail.link_field)
        if not isinstance(url, str):
            continue
        title = str(link.get("notice_title") or "")
        parsed = urlsplit(url)
        path = parsed.path.lower()
        is_pdf = path.endswith(".pdf") or DOCUMENT_PDF_PATH.fullmatch(unquote(path)) or (
            path.startswith("/documents/") and re.search(r"\.pdf(?:$|&)", unquote(parsed.query), re.I)
        )
        if is_pdf or (
            path.endswith((".jpg", ".jpeg", ".png", ".webp", ".tiff"))
            and NOTICE_WORDS.search(f"{path} {title}")
        ):
            targets.setdefault(url.split("#", 1)[0], (title, link.get("source_listing_url")))
    remaining = [url for url in targets if url not in checked]
    # Try newly discovered documents before retrying failed downloads.
    selected = sorted(remaining, key=lambda url: failed.get(url, 0))[:detail.max_items]
    if not targets:
        warnings.append("No direct PDF or labeled image notice links were found on the source page.")
    if len(remaining) > len(selected):
        warnings.append(f"Processing {len(selected)} of {len(remaining)} remaining notice links.")
    rows = {}
    failures = []
    successes = []
    for index, url in enumerate(selected, 1):
        title, listing_url = targets[url]
        await progress(f"Reading notice {index} of {len(selected)}")
        try:
            data, mime = await asyncio.to_thread(_fetch_document, url, host)
            row, issue = await asyncio.to_thread(_candidate, data, mime, url, title)
            if listing_url:
                row["source_listing_url"] = listing_url
        except (OSError, RuntimeError, ValueError) as exc:
            failures.append(url)
            warnings.append(f"Notice {index} could not be read: {exc}")
            continue
        if issue:
            warnings.append(f"Notice {index} needs manual review: {issue}")
        successes.append(url)
        rows.setdefault(row["auction_id"], row)
    if batch is not None:
        checked_count = len(targets.keys() & checked) + len(successes)
        batch["summary"].update(
            total=len(targets), checked=checked_count, remaining=len(targets) - checked_count,
            attempted=len(selected), failed=len(failures),
        )
        batch["checked_urls"].extend(successes)
        batch["failed_urls"].extend(failures)
    elif selected and not rows:
        raise ScrapeError("No notice could be read. " + warnings[-1])
    return list(rows.values())
