"""
Open-source SARFAESI notice extractor (PyMuPDF + pdfplumber + RapidOCR + dateparser).
Zero paid API keys required: Tier-1 digital PDFs use PyMuPDF/pdfplumber directly,
and Tier-2 scanned/image-only PDFs use RapidOCR (ONNX CPU) with optional Tesseract fallback.
"""

import io
import logging
import re
from typing import List, Optional

import dateparser
import pymupdf as fitz

from models.auction_schema import (
    AssetCategory,
    ExtractedAuctionProperty,
    NoticeExtractionBatch,
    PossessionType,
)
from ocr_pipeline.pdf_router import RoutePath, RoutedDocument

logger = logging.getLogger("auction_engine.opensource_extractor")

KNOWN_BANKS = (
    "State Bank of India",
    "Indian Bank",
    "Indian Overseas Bank",
    "Canara Bank",
    "Bank of Baroda",
    "Punjab National Bank",
    "Union Bank of India",
    "Central Bank of India",
    "UCO Bank",
    "Bank of India",
    "ICICI Bank",
    "HDFC Bank",
    "Axis Bank",
)

TN_DISTRICTS = (
    "Ariyalur", "Chengalpattu", "Chennai", "Coimbatore", "Cuddalore",
    "Dharmapuri", "Dindigul", "Erode", "Kallakurichi", "Kanchipuram",
    "Kanyakumari", "Karur", "Krishnagiri", "Madurai", "Mayiladuthurai",
    "Nagapattinam", "Namakkal", "Nilgiris", "Perambalur", "Pudukkottai",
    "Ramanathapuram", "Ranipet", "Salem", "Sivaganga", "Tenkasi",
    "Thanjavur", "Theni", "Thoothukudi", "Tiruchirappalli", "Tirunelveli",
    "Tirupathur", "Tirupattur", "Tiruppur", "Tiruvallur", "Thiruvallur",
    "Tiruvannamalai", "Tiruvarur", "Vellore", "Villupuram", "Viluppuram",
    "Virudhunagar", "Trichy", "Hosur", "Nagercoil", "Tuticorin", "Ooty",
)

MAX_OCR_PAGES = 10


_rapidocr_instance = None


def _get_rapidocr():
    """Lazily initialize CPU-friendly RapidOCR ONNX engine."""
    global _rapidocr_instance
    if _rapidocr_instance is None:
        from rapidocr_onnxruntime import RapidOCR
        _rapidocr_instance = RapidOCR()
    return _rapidocr_instance


def _run_rapidocr_on_image_bytes(img_bytes: bytes) -> str:
    """Run RapidOCR on raw PNG/JPEG bytes and join recognized text lines."""
    try:
        ocr_engine = _get_rapidocr()
        result, _ = ocr_engine(img_bytes)
        if not result:
            return ""
        return "\n".join(str(line[1]).strip() for line in result if len(line) >= 2 and line[1])
    except Exception as exc:
        logger.warning("RapidOCR execution failed: %s", exc)
        return ""


def _extract_ocr_text_if_available(routed: RoutedDocument) -> str:
    """Tier-2 open-source OCR: RapidOCR (ONNX CPU) primary, optional pytesseract fallback."""
    if routed.text_content:
        return routed.text_content
    if not routed.file_bytes:
        return ""

    page_images: List[bytes] = []
    if routed.mime_type == "application/pdf":
        try:
            doc = fitz.open(stream=routed.file_bytes, filetype="pdf")
            for page_idx in range(min(len(doc), MAX_OCR_PAGES)):
                pix = doc[page_idx].get_pixmap(dpi=200)
                page_images.append(pix.tobytes("png"))
            doc.close()
        except Exception as exc:
            logger.warning("PyMuPDF page rendering for OCR failed: %s", exc)
            return ""
    else:
        page_images.append(routed.file_bytes)

    # 1. Primary: RapidOCR (CPU-friendly PaddleOCR ONNX)
    rapid_pages = [_run_rapidocr_on_image_bytes(img) for img in page_images]
    rapid_text = "\n".join(p for p in rapid_pages if p.strip())
    if rapid_text.strip():
        return rapid_text

    # 2. Optional Fallback: pytesseract
    try:
        import pytesseract  # type: ignore
        from PIL import Image  # type: ignore
        pages = [pytesseract.image_to_string(Image.open(io.BytesIO(img))) for img in page_images]
        return "\n".join(pages)
    except ImportError:
        logger.debug("pytesseract not installed; RapidOCR was primary engine.")
        return ""
    except Exception as exc:
        logger.warning("Tesseract OCR fallback failed: %s", exc)
        return ""


def _parse_auction_date(text: str) -> Optional[str]:
    """Extract and normalize auction date via regex + dateparser (DMY order)."""
    date_m = re.search(
        r"(?:e-?auction\s*date|auction\s*date|date\s*of\s*(?:e-?)?auction|sale\s*date)\s*(?:&?\s*time)?\s*[:\-]?\s*([A-Za-z0-9\s,/\.\-]{6,32})",
        text,
        flags=re.IGNORECASE,
    )
    if not date_m:
        return None

    candidate = re.split(r"(?:from|between|at|time|\n|\r)", date_m.group(1), maxsplit=1, flags=re.IGNORECASE)[0].strip(" :,-.")
    if not candidate or len(candidate) < 6:
        return None

    parsed = dateparser.parse(
        candidate,
        settings={"DATE_ORDER": "DMY", "STRICT_PARSING": True},
    )
    if parsed and 2020 <= parsed.year <= 2100:
        return parsed.strftime("%Y-%m-%dT11:00:00+05:30")
    return None


def _parse_inr_amount(text: str, labels: tuple) -> Optional[int]:
    for label in labels:
        pattern = rf"{label}\s*[:\-]?\s*(?:Rs\.?|INR|₹)?\s*([\d,]*\d(?:\.\d+)?)\s*(lakhs?|lacs?|crores?|cr)?"
        m = re.search(pattern, text, flags=re.IGNORECASE)
        if m:
            num = float(m.group(1).replace(",", ""))
            unit = (m.group(2) or "").lower()
            if "crore" in unit or unit == "cr":
                num *= 10000000
            elif "lakh" in unit or "lac" in unit:
                num *= 100000
            return int(round(num))
    return None


class OpenSourceAuctionExtractor:
    """Deterministic open-source SARFAESI notice parser."""

    def extract(self, routed: RoutedDocument) -> NoticeExtractionBatch:
        text = routed.text_content or ""
        if routed.route == RoutePath.MULTIMODAL_VISION and not text:
            text = _extract_ocr_text_if_available(routed)

        if not text.strip():
            return NoticeExtractionBatch(properties=[])

        lower_t = text.lower()
        compact_t = re.sub(r"\s+", "", lower_t)
        bank_name = next(
            (b for b in KNOWN_BANKS if b.lower() in lower_t or b.lower().replace(" ", "") in compact_t),
            "Public Sector Bank",
        )
        district = next(
            (d for d in TN_DISTRICTS if d.lower() in lower_t or d.lower().replace(" ", "") in compact_t),
            None,
        )

        reserve = _parse_inr_amount(text, ("reserve price", "upset price"))
        if reserve is None or reserve <= 0:
            logger.warning("Reserve price not found or non-positive in notice; skipping fabrication.")
            return NoticeExtractionBatch(properties=[])
        emd = _parse_inr_amount(text, ("earnest money", "emd")) or int(round(reserve * 0.1))

        survey_matches = re.findall(
            r"(?:S\.?\s*F\.?\s*No\.?|R\.?\s*S\.?\s*No\.?|T\.?\s*S\.?\s*No\.?|Sy\.?\s*No\.?|SFNO|S\.?\s*No\.?|Survey\s*(?:No\.?|Number))\s*[:\-]?\s*([0-9]+(?:/[0-9A-Za-z]+)*)",
            text,
            flags=re.IGNORECASE,
        )
        survey_numbers: List[str] = list(dict.fromkeys(survey_matches))[:10]

        if "physical" in lower_t:
            possession = PossessionType.PHYSICAL
        elif "symbolic" in lower_t:
            possession = PossessionType.SYMBOLIC
        else:
            possession = PossessionType.UNKNOWN

        if "flat" in lower_t or "apartment" in lower_t:
            category = AssetCategory.FLAT_APARTMENT
        elif "commercial" in lower_t or "shop" in lower_t or "office" in lower_t:
            category = AssetCategory.COMMERCIAL
        elif "industrial" in lower_t or "factory" in lower_t:
            category = AssetCategory.INDUSTRIAL
        elif "house" in lower_t or "villa" in lower_t:
            category = AssetCategory.HOUSE_VILLA
        else:
            category = AssetCategory.LAND_PLOT

        auction_date = _parse_auction_date(text)

        locality_m = re.search(
            r"(?:situated\s+at|village|locality|nagar)\s*[:\-]?\s*([A-Za-z0-9\s\.\-]{3,45}?)(?:,|\s+taluk|\s+district|\n)",
            text,
            flags=re.IGNORECASE,
        )
        village_or_locality = locality_m.group(1).strip() if locality_m else (district or "Unknown")

        pincode_m = re.search(r"\b(6\d{5})\b", text)
        pincode = pincode_m.group(1) if pincode_m else None

        phone_m = re.search(r"(?:\+91[\-\s]?)?[6-9]\d{9}", text)
        contact_phone = phone_m.group(0).strip() if phone_m else None

        portal_m = re.search(r"https?://(?:www\.)?(?:baanknet\.com|mstcecommerce\.com|bankeauctions\.com|ibapi\.in)[^\s,;]*", text, flags=re.IGNORECASE)
        bidding_portal_url = portal_m.group(0).rstrip(".)") if portal_m else None

        borrower_m = re.search(r"borrower(?:\s*name)?\s*[:\-]\s*([^\n\r]{3,80})", text, flags=re.IGNORECASE)
        borrower_name = borrower_m.group(1).strip() if borrower_m else None

        area_m = re.search(r"(\d[\d,\.]*\s*(?:sq\.?\s*ft|sqft|cents|acres|grounds?))", text, flags=re.IGNORECASE)
        area_desc = area_m.group(1) if area_m else "See auction notice"

        prop = ExtractedAuctionProperty(
            bank_name=bank_name,
            borrower_name=borrower_name,
            asset_category=category,
            possession_type=possession,
            survey_numbers=survey_numbers,
            village_or_locality=village_or_locality,
            district=district,
            pincode=pincode,
            area_description=area_desc,
            reserve_price_inr=reserve,
            emd_amount_inr=emd,
            auction_date=auction_date,
            contact_phone=contact_phone,
            bidding_portal_url=bidding_portal_url,
        )
        return NoticeExtractionBatch(properties=[prop])
