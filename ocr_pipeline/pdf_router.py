
"""
PyMuPDF + pdfplumber smart router to discriminate digital text PDFs from scanned PDFs
and legacy-encoded Tamil newspaper clippings.
Routes digital PDFs to Tier-1 fast text/table/image extraction and scanned/image
documents to Tier-2 open-source RapidOCR.
"""

import hashlib
import io
import logging
import mimetypes
import re
from dataclasses import dataclass, field
from enum import Enum
from pathlib import Path
from typing import List, Optional, Union

import pymupdf as fitz

logger = logging.getLogger("auction_engine.router")


class RoutePath(str, Enum):
    """Execution pathway for OCR / extraction."""
    DIGITAL_TEXT = "DIGITAL_TEXT"
    MULTIMODAL_VISION = "MULTIMODAL_VISION"


@dataclass
class RoutedDocument:
    """Routing metadata and payload ready for LLM/OCR consumption."""
    route: RoutePath
    mime_type: str
    text_content: Optional[str] = None
    file_bytes: Optional[bytes] = None
    file_path: Optional[str] = None
    page_count: int = 1
    reason: str = ""
    content_sha256: Optional[str] = None
    extracted_images: List[bytes] = field(default_factory=list)
    extracted_tables: List[List[str]] = field(default_factory=list)


def _extract_pdfplumber_tables(
    file_bytes: Optional[bytes] = None,
    file_path: Optional[str] = None,
) -> List[List[str]]:
    """Tier-1 pdfplumber table extraction for structured bank auction notice tables."""
    try:
        import pdfplumber
    except ImportError:
        return []

    rows: List[List[str]] = []
    try:
        src = io.BytesIO(file_bytes) if file_bytes else file_path
        if not src:
            return []
        with pdfplumber.open(src) as pdf:
            for page in pdf.pages:
                for table in page.extract_tables() or []:
                    for row in table:
                        cleaned = [str(cell).strip().replace("\n", " ") for cell in (row or []) if cell and str(cell).strip()]
                        if cleaned:
                            rows.append(cleaned)
    except Exception as exc:
        logger.debug("pdfplumber table extraction skipped: %s", exc)
    return rows


def compress_image_bytes(img_bytes: bytes, max_dim: int = 1280, quality: int = 80) -> Optional[bytes]:
    """Compress and optionally resize raw image bytes to JPEG using Pillow/PyMuPDF (no raw bytea bloat)."""
    if not img_bytes:
        return None
    try:
        from PIL import Image

        with Image.open(io.BytesIO(img_bytes)) as img:
            if img.width < 80 or img.height < 80:
                return None  # Skip tiny UI icons / spacer images
            if img.mode != "RGB":
                img = img.convert("RGB")
            if img.width > max_dim or img.height > max_dim:
                img.thumbnail((max_dim, max_dim), Image.Resampling.LANCZOS)
            buf = io.BytesIO()
            img.save(buf, format="JPEG", quality=quality, optimize=True)
            return buf.getvalue()
    except ImportError:
        pass
    except Exception as exc:
        logger.debug("Pillow image compression skipped (%s); trying PyMuPDF.", exc)

    try:
        pix = fitz.Pixmap(img_bytes)
        if pix.width < 80 or pix.height < 80:
            return None  # Skip tiny UI icons / spacer images
        if pix.n - pix.alpha > 3:  # CMYK or non-RGB colorspace
            pix = fitz.Pixmap(fitz.csRGB, pix)
        elif pix.alpha:
            pix = fitz.Pixmap(pix, 0)  # Drop alpha channel for JPEG
        return pix.tobytes("jpeg", jpg_quality=quality)
    except Exception as exc:
        logger.debug("Image compression skipped (%s); returning original bytes.", exc)
        return img_bytes


def _extract_embedded_images(doc, max_images: int = 6) -> List[bytes]:
    """Tier-1 PyMuPDF embedded image extraction with size filtering and JPEG compression."""
    images: List[bytes] = []
    seen_xrefs = set()
    for pno in range(len(doc)):
        if len(images) >= max_images:
            break
        try:
            for img_info in doc[pno].get_images(full=True):
                xref = img_info[0]
                if xref in seen_xrefs:
                    continue
                seen_xrefs.add(xref)
                base_img = doc.extract_image(xref)
                raw = base_img.get("image")
                if not raw or len(raw) < 4096:
                    continue
                w, h = base_img.get("width", 0), base_img.get("height", 0)
                if w and h and (w < 80 or h < 80):
                    continue
                compressed = compress_image_bytes(raw)
                if compressed:
                    images.append(compressed)
                    if len(images) >= max_images:
                        break
        except Exception as exc:
            logger.debug("Image extraction failed on page %d: %s", pno + 1, exc)
    return images


# Keywords indicating genuine SARFAESI sale notice text
SARFAESI_KEYWORDS = ("reserve", "emd", "sarfaesi", "survey")

# Known non-Unicode legacy Tamil font names used in Indian regional newspapers & deeds
LEGACY_TAMIL_FONTS = (
    "bamini",
    "tab_",
    "tab-",
    "tam_",
    "tam-",
    "senthamil",
    "vanavil",
    "kamban",
    "softview",
    "shree",
    "dinamani",
    "vikatan",
)


def has_legacy_tamil_encoding(doc: "fitz.Document", text: str) -> bool:
    """
    Detect whether a PDF uses legacy ASCII-mapped Tamil fonts (Bamini, TAB, TAM)
    which result in corrupted mojibake when read as plain digital text.
    """
    # 1. Inspect font metadata across all pages
    for page_index in range(len(doc)):
        try:
            fonts = doc.get_page_fonts(page_index)
            for font in fonts:
                font_name = (font[3] or "").lower()
                if any(leg in font_name for leg in LEGACY_TAMIL_FONTS):
                    logger.info("Detected legacy Tamil font '%s' on page %d", font_name, page_index + 1)
                    return True
        except Exception as e:
            logger.debug("Could not inspect page fonts: %s", e)

    # 2. Check for characteristic glyph corruption / replacement indicators
    if "\ufffd" in text and text.count("\ufffd") > 5:
        return True

    return False


def route_document(
    input_source: Union[str, Path, bytes],
    file_name: Optional[str] = None,
    mime_type: Optional[str] = None,
) -> RoutedDocument:
    """
    Evaluate document content and route to DIGITAL_TEXT or MULTIMODAL_VISION.

    Rules:
      1. Image files (.jpg, .png, .webp, etc.) -> MULTIMODAL_VISION directly.
      2. PDF files with PyMuPDF:
         - Count total alphanumeric characters.
         - Check for presence of SARFAESI keywords.
         - Check for legacy Tamil font encodings.
         - If alphanumeric count >= 300 AND has keywords AND NOT legacy Tamil -> DIGITAL_TEXT.
         - Otherwise -> MULTIMODAL_VISION.
    """
    file_bytes: Optional[bytes] = None
    file_path_str: Optional[str] = None
    resolved_mime = mime_type

    # Determine input type & load bytes/path
    if isinstance(input_source, (str, Path)):
        path = Path(input_source)
        file_path_str = str(path.resolve())
        if not path.exists():
            raise FileNotFoundError(f"Input document not found: {file_path_str}")
        file_bytes = path.read_bytes()
        if not resolved_mime:
            guessed_mime, _ = mimetypes.guess_type(file_path_str)
            resolved_mime = guessed_mime or "application/octet-stream"
        if not file_name:
            file_name = path.name
    elif isinstance(input_source, bytes):
        file_bytes = input_source
        if not resolved_mime:
            if file_name:
                guessed_mime, _ = mimetypes.guess_type(file_name)
                resolved_mime = guessed_mime or "application/pdf"
            else:
                resolved_mime = "application/pdf"

    content_sha256 = hashlib.sha256(file_bytes).hexdigest() if file_bytes else None

    # Identify if image
    ext = Path(file_name or "").suffix.lower()
    is_image = ext in (".jpg", ".jpeg", ".png", ".webp", ".tif", ".tiff", ".bmp") or (
        resolved_mime and resolved_mime.startswith("image/")
    )

    if is_image:
        compressed_img = compress_image_bytes(file_bytes) if file_bytes else None
        return RoutedDocument(
            route=RoutePath.MULTIMODAL_VISION,
            mime_type=resolved_mime or "image/jpeg",
            file_bytes=file_bytes,
            file_path=file_path_str,
            page_count=1,
            reason="Image notice file (newspaper clipping) routes to Multimodal Vision",
            content_sha256=content_sha256,
            extracted_images=[compressed_img] if compressed_img else [],
        )

    # Process PDF with PyMuPDF (Tier-1: Fast digital text + embedded image extraction)
    try:
        if file_bytes:
            doc = fitz.open(stream=file_bytes, filetype="pdf")
        else:
            doc = fitz.open(file_path_str)

        page_count = len(doc)
        page_texts: List[str] = []

        for pno in range(page_count):
            page_texts.append(doc[pno].get_text("text", sort=True))

        full_text = "\n".join(page_texts)
        alphanumeric_chars = re.findall(r"[a-zA-Z0-9]", full_text)
        alphanumeric_count = len(alphanumeric_chars)
        lower_text = full_text.lower()

        has_sarfaesi_keywords = any(kw in lower_text for kw in SARFAESI_KEYWORDS)
        legacy_tamil = has_legacy_tamil_encoding(doc, full_text)
        embedded_images = _extract_embedded_images(doc)

        doc.close()

        # Decision rule: >= 300 alphanumeric chars, has keywords, and no legacy fonts
        if alphanumeric_count >= 300 and has_sarfaesi_keywords and not legacy_tamil:
            extracted_tables = _extract_pdfplumber_tables(file_bytes=file_bytes, file_path=file_path_str)
            if extracted_tables:
                table_text = "\n".join(" | ".join(r) for r in extracted_tables)
                full_text = f"{full_text}\n\n[EXTRACTED_TABLES]\n{table_text}"
            return RoutedDocument(
                route=RoutePath.DIGITAL_TEXT,
                mime_type="text/plain",
                text_content=full_text,
                file_bytes=file_bytes,
                file_path=file_path_str,
                page_count=page_count,
                reason=f"Digital PDF with {alphanumeric_count} chars and SARFAESI keywords",
                content_sha256=content_sha256,
                extracted_images=embedded_images,
                extracted_tables=extracted_tables,
            )
        else:
            reasons = []
            if alphanumeric_count < 300:
                reasons.append(f"low character count ({alphanumeric_count} < 300)")
            if not has_sarfaesi_keywords:
                reasons.append("missing SARFAESI keywords")
            if legacy_tamil:
                reasons.append("legacy Bamini/TAB Tamil encoding detected")

            return RoutedDocument(
                route=RoutePath.MULTIMODAL_VISION,
                mime_type="application/pdf",
                file_bytes=file_bytes,
                file_path=file_path_str,
                page_count=page_count,
                reason=f"Scanned / legacy PDF: {', '.join(reasons)}",
                content_sha256=content_sha256,
                extracted_images=embedded_images,
            )

    except Exception as e:
        logger.warning("PyMuPDF failed to process PDF: %s. Routing to Multimodal Vision.", e)
        return RoutedDocument(
            route=RoutePath.MULTIMODAL_VISION,
            mime_type=resolved_mime or "application/pdf",
            file_bytes=file_bytes,
            file_path=file_path_str,
            page_count=1,
            reason=f"PyMuPDF parse error ({e}); falling back to Multimodal Vision",
            content_sha256=content_sha256,
        )
