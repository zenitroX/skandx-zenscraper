"""
Unit and integration test suite for Bank Auction Scraping & Multimodal OCR Microservice.
Verifies:
  1. Pydantic schema validation for bilingual SARFAESI notices.
  2. area_sqft land unit conversion logic (Cents, Acres, Grounds, Sq.m).
  3. Deterministic asset fingerprinting across heterogeneous survey number formats.
  4. Sanity auto-moderation checks (EMD threshold, low reserve price, missing surveys).
  5. Repeat auction price drop calculation and history tracking.
  6. Document router pathway selection (Digital Text vs Multimodal Vision).
"""

import pytest
from database.fingerprint import (
    generate_asset_fingerprint,
    generate_auction_event_hash,
    normalize_survey_number,
)
from database.supabase_client import evaluate_sanity, prepare_auction_record
from models.auction_schema import (
    AssetCategory,
    ExtractedAuctionProperty,
    NoticeExtractionBatch,
    PossessionType,
    PropertyBoundaries,
    ReviewStatus,
    convert_area_description_to_sqft,
)
from ocr_pipeline.pdf_router import RoutePath, route_document

# Sample bilingual (Tamil + English) SARFAESI sale notice text mock
SAMPLE_BILINGUAL_SARFAESI_TEXT = """
STATE BANK OF INDIA - STRESSED ASSETS RECOVERY BRANCH (SARB), COIMBATORE
இ-ஏல விற்பனை அறிவிப்பு (E-Auction Sale Notice under SARFAESI Act, 2002)

Borrower: Thiru. K. Rangarajan, S/o. Kandasamy
Property 1:
All that piece and parcel of land and residential building situated at Coimbatore District,
Sulur Taluk, No. 24, Irugur Village, S.F. No. 124/2A and S.F. No. 125, Patta No. 452.
Extent: Land measuring 5 Cents (2178 Sq.ft) with 1200 Sq.ft RCC building.
Boundaries:
North by: 20 feet East-West Road (வடக்கு: 20 அடி ரோடு)
South by: Property of Murugesan (தெற்கு: முருகேசன் இடம்)
East by: S.F. No. 124/2B land (கிழக்கு: க.ச.எண் 124/2B நிலம்)
West by: Panchayat Pipe Line (மேற்கு: பஞ்சாயத்து குழாய்)
Possession Type: நேரடி சுவாதீனம் (Physical Possession)
Reserve Price: Rs. 45,00,000/- (Rupees Forty Five Lakhs Only)
EMD Amount: Rs. 4,50,000/- (10% of Reserve Price)
Bid Increment: Rs. 50,000/-
Auction Date & Time: 25-11-2026 from 11:00 AM to 01:00 PM
EMD Submission Last Date: 23-11-2026 up to 5:00 PM

Borrower: M/s. Annur Agro Enterprises
Property 2:
Commercial warehouse situated at Annur Village, S.F. No. 89/1, Door No. 12/B.
Extent: 1 Acre 25 Cents.
Possession Type: அடையாள சுவாதீனம் (Symbolic Possession)
Reserve Price: Rs. 1,20,00,000/-
EMD Amount: Rs. 12,00,000/-
Auction Date & Time: 25-11-2026 from 02:00 PM to 04:00 PM
Portal: https://baanknet.com
"""


def test_bilingual_pydantic_schema_validation():
    """Verify that structured properties extracted from bilingual notice validate cleanly against Pydantic V2 schema."""
    prop1 = ExtractedAuctionProperty(
        bank_name="State Bank of India",
        branch_name="SARB Coimbatore",
        borrower_name="Thiru. K. Rangarajan",
        asset_category=AssetCategory.HOUSE_VILLA,
        possession_type=PossessionType.PHYSICAL,
        survey_numbers=["S.F. No. 124/2A", "125"],
        patta_or_door_no="Patta No. 452",
        village_or_locality="Irugur",
        taluk="Sulur",
        district="Coimbatore",
        state="Tamil Nadu",
        pincode="641103",
        area_description="5 Cents with 1200 Sq.ft RCC building",
        area_sqft=2178.0,
        boundaries=PropertyBoundaries(
            north="20 feet East-West Road",
            south="Property of Murugesan",
            east="S.F. No. 124/2B land",
            west="Panchayat Pipe Line",
        ),
        reserve_price_inr=4500000,
        emd_amount_inr=450000,
        bid_increment_inr=50000,
        emd_last_date="2026-11-23T17:00:00",
        auction_date="2026-11-25T11:00:00",
        bidding_portal_url="https://baanknet.com",
    )

    prop2 = ExtractedAuctionProperty(
        bank_name="State Bank of India",
        borrower_name="M/s. Annur Agro Enterprises",
        asset_category=AssetCategory.COMMERCIAL,
        possession_type=PossessionType.SYMBOLIC,
        survey_numbers=["89/1"],
        patta_or_door_no="Door No. 12/B",
        village_or_locality="Annur",
        district="Coimbatore",
        state="Tamil Nadu",
        area_description="1 Acre 25 Cents",
        reserve_price_inr=12000000,
        emd_amount_inr=1200000,
        auction_date="2026-11-25T14:00:00",
        bidding_portal_url="https://baanknet.com",
    )

    batch = NoticeExtractionBatch(properties=[prop1, prop2])

    assert len(batch.properties) == 2
    assert batch.properties[0].possession_type == PossessionType.PHYSICAL
    assert batch.properties[1].possession_type == PossessionType.SYMBOLIC
    assert batch.properties[0].reserve_price_inr == 4500000
    assert batch.properties[1].reserve_price_inr == 12000000
    # Auto-computed area_sqft for prop2 (1 Acre 25 Cents: 43560 + 25 * 435.6 = 54450)
    assert batch.properties[1].area_sqft == 54450.0


def test_area_sqft_conversion_logic():
    """Verify accurate conversion of diverse Indian and regional Tamil Nadu land units to square feet."""
    # 1 Cent = 435.6 sqft
    assert convert_area_description_to_sqft("10 Cents") == pytest.approx(4356.0, rel=1e-3)
    assert convert_area_description_to_sqft("5.5 Cents") == pytest.approx(2395.8, rel=1e-3)

    # 1 Ground = 2,400 sqft
    assert convert_area_description_to_sqft("2 Grounds") == pytest.approx(4800.0, rel=1e-3)

    # 1 Acre = 43,560 sqft
    assert convert_area_description_to_sqft("2 Acres") == pytest.approx(87120.0, rel=1e-3)

    # Combined: 1 Acre 25 Cents -> 43560 + 10890 = 54,450 sqft
    assert convert_area_description_to_sqft("1 Acre 25 Cents") == pytest.approx(54450.0, rel=1e-3)
    assert convert_area_description_to_sqft("1 Acre and 25 Cents") == pytest.approx(54450.0, rel=1e-3)

    # Square Feet
    assert convert_area_description_to_sqft("2400 Sq.ft") == pytest.approx(2400.0, rel=1e-3)
    assert convert_area_description_to_sqft("1500 sqft") == pytest.approx(1500.0, rel=1e-3)

    # 1 Sq. Meter = 10.7639 sqft
    assert convert_area_description_to_sqft("100 Sq. Meters") == pytest.approx(1076.39, rel=1e-3)

    # 1 Hectare = 107,639 sqft
    assert convert_area_description_to_sqft("1 Hectare") == pytest.approx(107639.0, rel=1e-3)


def test_asset_fingerprint_deterministic_and_fuzzy_format_matching():
    """
    Verify that generate_asset_fingerprint produces identical hashes even when
    survey numbers have varied prefixes, punctuation, spacing, or ordering:
    e.g. 'S.F. No. 124/2A, 125' vs '125, sfno 124/2a'.
    """
    bank = "Canara Bank"
    district = "Coimbatore"

    # Variant A: comma-separated with legal prefixes
    surveys_a = ["S.F. No. 124/2A, 125"]
    hash_a = generate_asset_fingerprint(bank, district, surveys_a)

    # Variant B: reversed order, lowercase prefix 'sfno'
    surveys_b = ["125, sfno 124/2a"]
    hash_b = generate_asset_fingerprint(bank, district, surveys_b)

    # Variant C: individual list items with different casing and spacing
    surveys_c = ["SF No: 124/2A", "Survey Number 125"]
    hash_c = generate_asset_fingerprint("canara bank", "COIMBATORE", surveys_c)

    assert hash_a == hash_b, f"Hash mismatch between variant A ({hash_a}) and B ({hash_b})"
    assert hash_a == hash_c, f"Hash mismatch between variant A ({hash_a}) and C ({hash_c})"


def test_auction_event_hash_deterministic():
    """Verify that auction event hash incorporates asset fingerprint and auction date (YYYY-MM-DD)."""
    fp = "abc123assetfingerprint"
    date_a = "2026-11-25T11:00:00+05:30"
    date_b = "2026-11-25T14:30:00Z"  # Same date prefix, different time
    date_c = "2026-12-10T11:00:00"

    hash_a = generate_auction_event_hash(fp, date_a)
    hash_b = generate_auction_event_hash(fp, date_b)
    hash_c = generate_auction_event_hash(fp, date_c)

    assert hash_a == hash_b
    assert hash_a != hash_c


def test_sanity_checker_catches_invalid_emd():
    """
    Verify that evaluate_sanity flags 'NEEDS_MANUAL_REVIEW' when:
      - EMD > 25% of reserve price (or EMD > reserve price)
      - EMD <= 0
      - Reserve price < 50,000 INR
      - Survey numbers are empty
    """
    # 1. Invalid EMD exceeding 25% (here EMD is 100% of reserve price)
    invalid_prop = ExtractedAuctionProperty(
        bank_name="Indian Overseas Bank",
        asset_category=AssetCategory.LAND_PLOT,
        possession_type=PossessionType.SYMBOLIC,
        survey_numbers=["45/2"],
        village_or_locality="Udumalpet",
        district="Tiruppur",
        area_description="10 Cents",
        reserve_price_inr=2000000,
        emd_amount_inr=2000000,  # Invalid: 100% instead of standard ~10%
        auction_date="2026-12-01T11:00:00",
    )
    status, reason = evaluate_sanity(invalid_prop)
    assert status == ReviewStatus.NEEDS_MANUAL_REVIEW
    assert "exceeds 25%" in (reason or "")

    # 2. Non-positive EMD
    invalid_prop.emd_amount_inr = 0
    status, reason = evaluate_sanity(invalid_prop)
    assert status == ReviewStatus.NEEDS_MANUAL_REVIEW
    assert "non-positive EMD" in (reason or "")

    # 3. Unusually low reserve price (< 50,000 INR)
    invalid_prop.emd_amount_inr = 3000
    invalid_prop.reserve_price_inr = 30000
    status, reason = evaluate_sanity(invalid_prop)
    assert status == ReviewStatus.NEEDS_MANUAL_REVIEW
    assert "below 50,000 INR" in (reason or "")

    # 4. Missing survey numbers
    valid_amounts_prop = ExtractedAuctionProperty(
        bank_name="Indian Overseas Bank",
        asset_category=AssetCategory.LAND_PLOT,
        possession_type=PossessionType.SYMBOLIC,
        survey_numbers=[],
        village_or_locality="Udumalpet",
        district="Tiruppur",
        area_description="10 Cents",
        reserve_price_inr=2000000,
        emd_amount_inr=200000,
        auction_date="2026-12-01T11:00:00",
    )
    status, reason = evaluate_sanity(valid_amounts_prop)
    assert status == ReviewStatus.NEEDS_MANUAL_REVIEW
    assert "No survey numbers" in (reason or "")

    # 5. Clean, valid property -> still NEEDS_MANUAL_REVIEW (never auto-published)
    valid_prop = ExtractedAuctionProperty(
        bank_name="Indian Overseas Bank",
        asset_category=AssetCategory.LAND_PLOT,
        possession_type=PossessionType.SYMBOLIC,
        survey_numbers=["45/2"],
        village_or_locality="Udumalpet",
        district="Tiruppur",
        area_description="10 Cents",
        reserve_price_inr=2000000,
        emd_amount_inr=200000,  # Exactly 10%
        auction_date="2026-12-01T11:00:00",
    )
    status, reason = evaluate_sanity(valid_prop)
    assert status == ReviewStatus.NEEDS_MANUAL_REVIEW
    assert reason == "Awaiting manual admin approval"


def test_opensource_extractor_parses_sarfaesi_text():
    from ocr_pipeline.opensource_extractor import OpenSourceAuctionExtractor
    from ocr_pipeline.pdf_router import RoutePath, RoutedDocument

    sample_text = (
        "E-AUCTION SALE NOTICE - SARFAESI ACT 2002\n"
        "Indian Bank, Adyar Branch, Chennai\n"
        "Property: Residential Plot at S.No. 142/3A, 1500 sq.ft, Physical Possession\n"
        "Reserve Price: Rs. 65,00,000\n"
        "Earnest Money Deposit (EMD): Rs. 6,50,000\n"
        "Auction Date: 28/12/2026\n"
    )
    routed = RoutedDocument(
        route=RoutePath.DIGITAL_TEXT,
        mime_type="application/pdf",
        text_content=sample_text,
        page_count=1,
    )
    batch = OpenSourceAuctionExtractor().extract(routed)
    assert len(batch.properties) == 1
    prop = batch.properties[0]
    assert prop.bank_name == "Indian Bank"
    assert prop.district == "Chennai"
    assert prop.reserve_price_inr == 6500000
    assert prop.emd_amount_inr == 650000
    assert "142/3A" in prop.survey_numbers


def test_price_drop_calculation_on_repeat_auction():
    """Verify that when an asset is re-auctioned with a price drop, previous price and drop % are captured."""
    property_data = ExtractedAuctionProperty(
        bank_name="Canara Bank",
        asset_category=AssetCategory.FLAT_APARTMENT,
        possession_type=PossessionType.PHYSICAL,
        survey_numbers=["201/1"],
        patta_or_door_no="Flat No. 3B",
        village_or_locality="R.S. Puram",
        district="Coimbatore",
        area_description="1250 Sq.ft",
        reserve_price_inr=4500000,  # Dropped from 50,00,000
        emd_amount_inr=450000,
        auction_date="2026-12-15T11:00:00",
    )

    # Simulate prior auction at Rs. 50 Lakhs
    record = prepare_auction_record(
        property_data=property_data,
        source_portal="Baanknet",
        source_pdf_url="notice_dec.pdf",
        previous_price=5000000,
    )

    assert record["reserve_price_inr"] == 4500000
    assert record["previous_reserve_price_inr"] == 5000000
    # Drop: ((50,00,000 - 45,00,000) / 50,00,000) * 100 = 10.00%
    assert record["price_drop_percentage"] == 10.0
    assert record["review_status"] == ReviewStatus.NEEDS_MANUAL_REVIEW.value


def test_document_router_image_handling(tmp_path):
    """Verify that image files (newspaper clippings) route directly to Multimodal Vision."""
    sample_img = tmp_path / "newspaper_notice.jpg"
    sample_img.write_bytes(b"\xff\xd8\xff\xe0\x00\x10JFIF" + b"\x00" * 50)

    routed = route_document(sample_img)
    assert routed.route == RoutePath.MULTIMODAL_VISION
    assert "image" in routed.mime_type
    assert "newspaper clipping" in routed.reason


def test_document_router_digital_pdf_handling(tmp_path):
    """Verify that a genuine digital text PDF with SARFAESI keywords routes to DIGITAL_TEXT."""
    try:
        import pymupdf as fitz
    except ImportError:
        try:
            import fitz
        except ImportError:
            pytest.skip("PyMuPDF (fitz) not available")

    pdf_path = tmp_path / "digital_sale_notice.pdf"
    doc = fitz.open()
    page = doc.new_page()
    sample_text = (
        "SARFAESI ACT 2002 SALE NOTICE. State Bank of India E-Auction Sale. "
        "The undersigned authorized officer hereby gives notice that the property "
        "bearing Survey No. 45/1 is put for auction. Reserve price is Rs. 50,00,000. "
        "EMD amount is Rs. 5,00,000. Possession type is Physical Possession. "
        "Auction date is 25-11-2026. Bidding portal is baanknet.com. "
        "Detailed terms and conditions are available at the bank portal. "
    ) * 3  # Ensure > 300 characters
    page.insert_textbox(fitz.Rect(50, 50, 550, 800), sample_text)
    doc.save(str(pdf_path))
    doc.close()

    routed = route_document(pdf_path)
    assert routed.route == RoutePath.DIGITAL_TEXT
    assert "Digital PDF" in routed.reason
    assert "sarfaesi" in (routed.text_content or "").lower()


def test_batch_json_parsing_and_pydantic_export():
    """Verify serialization and deserialization of NoticeExtractionBatch."""
    data = {
        "properties": [
            {
                "bank_name": "Canara Bank",
                "borrower_name": "R. Kumar",
                "asset_category": "LAND_PLOT",
                "possession_type": "PHYSICAL",
                "survey_numbers": ["102/1A", "102/1B"],
                "village_or_locality": "Perur",
                "district": "Coimbatore",
                "state": "Tamil Nadu",
                "area_description": "2400 Sq.ft",
                "reserve_price_inr": 3500000,
                "emd_amount_inr": 350000,
                "auction_date": "2026-11-30T10:00:00",
            }
        ]
    }
    batch = NoticeExtractionBatch.model_validate(data)
    assert len(batch.properties) == 1
    assert batch.properties[0].area_sqft == 2400.0

    # Ensure json export works
    json_str = batch.model_dump_json()
    assert "Canara Bank" in json_str
    assert "3500000" in json_str


def test_missing_or_noisy_auction_date_preserved_for_manual_review():
    """Verify listings with unparseable/missing auction_date are never dropped and flag NEEDS_MANUAL_REVIEW."""
    from ocr_pipeline.opensource_extractor import OpenSourceAuctionExtractor
    from ocr_pipeline.pdf_router import RoutedDocument

    noisy_text = (
        "STATE BANK OF INDIA SARFAESI E-AUCTION NOTICE. "
        "Survey No. 77/2A, Anna Nagar, Chennai. "
        "Reserve Price: Rs. 40,00,000/-. EMD: Rs. 4,00,000/-. "
        "Auction Date: [ILLEGIBLE SCAN]"
    )
    routed = RoutedDocument(
        route=RoutePath.DIGITAL_TEXT,
        mime_type="text/plain",
        text_content=noisy_text,
        page_count=1,
        reason="Test noisy date",
    )
    extractor = OpenSourceAuctionExtractor()
    batch = extractor.extract(routed)

    assert len(batch.properties) == 1
    prop = batch.properties[0]
    assert prop.auction_date is None

    record = prepare_auction_record(prop, source_portal="Test Portal")
    assert record["auction_date"] is None
    assert record["review_status"] == ReviewStatus.NEEDS_MANUAL_REVIEW.value
    assert "auction date" in (record["review_notes"] or "").lower()


def test_document_dedup_check_before_upload():
    """Verify check-before-upload skips unchanged source_pdf_url or matching content_sha256."""
    from database.supabase_client import AuctionDatabaseClient

    db = AuctionDatabaseClient(dry_run=True)
    existing = {"https://bank.sbi/notice1.pdf": "abc123def456"}

    assert db.is_document_unchanged("https://bank.sbi/notice1.pdf", "abc123def456", existing) is True
    assert db.is_document_unchanged("https://bank.sbi/notice1.pdf", "new_corrigendum_hash", existing) is False
    assert db.is_document_unchanged("https://bank.sbi/other.pdf", "abc123def456", existing) is True
    assert db.is_document_unchanged("https://bank.sbi/new.pdf", "brand_new_hash", existing) is False


def test_pymupdf_image_compression_and_sha256(tmp_path):
    """Verify RoutedDocument computes content_sha256 and compresses valid images via PyMuPDF."""
    import pymupdf
    from ocr_pipeline.pdf_router import compress_image_bytes

    pdf_path = tmp_path / "sample_with_hash.pdf"
    doc = pymupdf.open()
    page = doc.new_page()
    page.insert_textbox(
        pymupdf.Rect(50, 50, 500, 700),
        ("SARFAESI ACT 2002 E-AUCTION NOTICE. State Bank of India. Reserve price Rs. 50,00,000. EMD Rs. 5,00,000. Survey No 12/1. " * 4),
    )
    doc.save(str(pdf_path))
    doc.close()

    routed = route_document(pdf_path)
    assert routed.content_sha256 is not None and len(routed.content_sha256) == 64

    pix = pymupdf.Pixmap(pymupdf.csRGB, (0, 0, 120, 120), False)
    raw_png = pix.tobytes("png")
    compressed = compress_image_bytes(raw_png)
    assert compressed is not None and len(compressed) > 0


def test_rapidocr_tier2_extraction_without_gemini_key(tmp_path, monkeypatch):
    """Verify Tier-2 RapidOCR extracts structured auction details from a rendered image without GEMINI_API_KEY."""
    import pymupdf
    from ocr_pipeline.opensource_extractor import OpenSourceAuctionExtractor

    monkeypatch.delenv("GEMINI_API_KEY", raising=False)

    # Create a PDF, render it to a PNG image (simulating a scanned notice), and route it
    doc = pymupdf.open()
    page = doc.new_page(width=800, height=500)
    page.insert_textbox(
        pymupdf.Rect(40, 40, 760, 460),
        (
            "STATE BANK OF INDIA\n"
            "E-AUCTION SALE NOTICE\n"
            "Survey No. 88/3, Adyar, Chennai 600020\n"
            "Reserve Price: Rs. 75,00,000\n"
            "EMD: Rs. 7,50,000\n"
            "Auction Date: 15 Dec 2026\n"
            "Contact: 9876543210\n"
            "Portal: https://baanknet.com"
        ),
        fontsize=18,
    )
    img_path = tmp_path / "scanned_notice.png"
    page.get_pixmap(dpi=150).save(str(img_path))
    doc.close()

    routed = route_document(img_path)
    assert routed.route == RoutePath.MULTIMODAL_VISION

    extractor = OpenSourceAuctionExtractor()
    batch = extractor.extract(routed)
    assert len(batch.properties) == 1
    prop = batch.properties[0]
    assert prop.bank_name == "State Bank of India"
    assert prop.reserve_price_inr == 7500000
    assert prop.emd_amount_inr == 750000
    assert prop.auction_date == "2026-12-15T11:00:00+05:30"
    assert prop.contact_phone == "9876543210"
    assert prop.bidding_portal_url == "https://baanknet.com"


def test_dateparser_natural_indian_formats():
    """Verify dateparser handles textual months and dot-separated dates."""
    from ocr_pipeline.opensource_extractor import _parse_auction_date

    assert _parse_auction_date("Auction Date: 25 Nov 2026 from 11 AM") == "2026-11-25T11:00:00+05:30"
    assert _parse_auction_date("E-Auction Date: 05.01.2027") == "2027-01-05T11:00:00+05:30"
    assert _parse_auction_date("Auction Date: [UNREADABLE]") is None


def test_admin_schedule_due_logic():
    """Verify is_scheduled_run_due respects admin-configured enabled flag and interval_hours."""
    from datetime import datetime, timedelta, timezone
    from database.supabase_client import is_scheduled_run_due

    now = datetime(2026, 12, 1, 12, 0, 0, tzinfo=timezone.utc)
    assert is_scheduled_run_due({"enabled": False, "interval_hours": 8}, now=now)[0] is False

    recent = (now - timedelta(hours=3)).isoformat()
    assert is_scheduled_run_due({"enabled": True, "interval_hours": 8, "last_scheduled_run_at": recent}, now=now)[0] is False

    elapsed = (now - timedelta(hours=8)).isoformat()
    assert is_scheduled_run_due({"enabled": True, "interval_hours": 8, "last_scheduled_run_at": elapsed}, now=now)[0] is True


def test_comma_formatted_area_conversion():
    """Verify comma-formatted area strings parse accurately into square feet."""
    assert convert_area_description_to_sqft("2,400 Sq.ft") == pytest.approx(2400.0, rel=1e-3)
    assert convert_area_description_to_sqft("1,250.50 sqft") == pytest.approx(1250.5, rel=1e-3)
    assert convert_area_description_to_sqft("1,000 Acres") == pytest.approx(43560000.0, rel=1e-3)
    assert convert_area_description_to_sqft("1,00,000") == pytest.approx(100000.0, rel=1e-3)


def test_parse_inr_amount_lone_comma_and_non_positive_reserve():
    """Verify _parse_inr_amount does not crash on lone comma and extractor rejects reserve <= 0."""
    from ocr_pipeline.opensource_extractor import OpenSourceAuctionExtractor, _parse_inr_amount
    from ocr_pipeline.pdf_router import RoutedDocument

    assert _parse_inr_amount("Reserve Price: Rs. ,", ("reserve price",)) is None
    assert _parse_inr_amount("Reserve Price: Rs. 0", ("reserve price",)) == 0

    routed = RoutedDocument(
        route=RoutePath.DIGITAL_TEXT,
        mime_type="text/plain",
        text_content="STATE BANK OF INDIA\nReserve Price: Rs. 0\nEMD: Rs. 0",
        page_count=1,
    )
    batch = OpenSourceAuctionExtractor().extract(routed)
    assert batch.properties == []


def test_is_document_unchanged_empty_recorded_hash():
    """Verify is_document_unchanged returns False when recorded_hash is empty or None."""
    from database.supabase_client import AuctionDatabaseClient

    db = AuctionDatabaseClient(dry_run=True)
    existing = {
        "https://bank.sbi/empty_hash.pdf": "",
        "https://bank.sbi/none_hash.pdf": None,
    }
    assert db.is_document_unchanged("https://bank.sbi/empty_hash.pdf", "abc123", existing) is False
    assert db.is_document_unchanged("https://bank.sbi/none_hash.pdf", None, existing) is False
    assert (
        db.is_document_unchanged(
            "https://bank.sbi/empty_hash.pdf",
            "abc123",
            existing,
            existing_sha_set={"abc123"},
        )
        is True
    )


def test_compress_image_bytes_resizing():
    """Verify compress_image_bytes resizes oversized images to fit within max_dim."""
    import io
    from PIL import Image
    from ocr_pipeline.pdf_router import compress_image_bytes

    large = Image.new("RGB", (2000, 1000), color=(20, 100, 180))
    buf = io.BytesIO()
    large.save(buf, format="PNG")

    compressed = compress_image_bytes(buf.getvalue(), max_dim=800, quality=80)
    assert compressed is not None
    with Image.open(io.BytesIO(compressed)) as out_img:
        assert max(out_img.size) <= 800
        assert out_img.size == (800, 400)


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


def test_opensource_extractor_matches_sf_rs_ts_surveys_and_fingerprint_fallback():
    """Verify S.F. No., R.S. No., T.S. No. extraction and empty-survey fingerprint fallback."""
    from ocr_pipeline.opensource_extractor import OpenSourceAuctionExtractor
    from ocr_pipeline.pdf_router import RoutedDocument

    text = (
        "STATE BANK OF INDIA SARFAESI E-AUCTION NOTICE\n"
        "Coimbatore District, S.F. No. 124/2A, R.S. No. 78/2B, T.S. No. 42/1\n"
        "Reserve Price: Rs. 35,00,000\nEMD: Rs. 3,50,000\nAuction Date: 28/12/2026\n"
    )
    routed = RoutedDocument(route=RoutePath.DIGITAL_TEXT, mime_type="text/plain", text_content=text)
    batch = OpenSourceAuctionExtractor().extract(routed)
    assert len(batch.properties) == 1
    assert batch.properties[0].survey_numbers == ["124/2A", "78/2B", "42/1"]

    fp_a = generate_asset_fingerprint("State Bank of India", "Coimbatore", [], fallback_id="Patta 101")
    fp_b = generate_asset_fingerprint("State Bank of India", "Coimbatore", [], fallback_id="Patta 202")
    assert fp_a != fp_b


def test_pdf_router_unicode_tamil_font_stays_tier1():
    """Verify Unicode Tamil fonts are not misclassified as legacy Bamini/TAB encodings."""
    from unittest.mock import MagicMock
    from ocr_pipeline.pdf_router import has_legacy_tamil_encoding

    unicode_doc = MagicMock()
    unicode_doc.__len__.return_value = 1
    unicode_doc.get_page_fonts.return_value = [(1, "ttf", "TrueType", "NotoSansTamil-Regular", "F1", "WinAnsi")]
    assert has_legacy_tamil_encoding(unicode_doc, "SARFAESI notice text") is False

    legacy_doc = MagicMock()
    legacy_doc.__len__.return_value = 1
    legacy_doc.get_page_fonts.return_value = [(1, "ttf", "TrueType", "Bamini", "F1", "WinAnsi")]
    assert has_legacy_tamil_encoding(legacy_doc, "mojibake") is True


def test_process_file_skips_pdf_upload_for_png_image(tmp_path):
    """Verify process_file does not upload PNG/WEBP image bytes as a PDF to auction-notices."""
    from unittest.mock import MagicMock
    from PIL import Image
    from main import process_file

    img_path = tmp_path / "clipping.png"
    Image.new("RGB", (120, 120), color=(255, 255, 255)).save(img_path, format="PNG")

    prop = ExtractedAuctionProperty(
        bank_name="Canara Bank",
        asset_category=AssetCategory.LAND_PLOT,
        possession_type=PossessionType.PHYSICAL,
        survey_numbers=["10/1"],
        village_or_locality="Perur",
        district="Coimbatore",
        area_description="5 Cents",
        reserve_price_inr=2500000,
        emd_amount_inr=250000,
        auction_date="2099-12-20T11:00:00+05:30",
    )
    extractor = MagicMock()
    extractor.extract.return_value = NoticeExtractionBatch(properties=[prop])

    db_client = MagicMock()
    db_client.is_document_unchanged.return_value = False
    db_client.upload_notice_and_images.return_value = (None, ["https://cdn.example/img.jpg"])
    db_client.upsert_property.return_value = {"auction_event_hash": "abc123", "review_status": "NEEDS_MANUAL_REVIEW"}

    extracted, _ = process_file(img_path, extractor=extractor, db_client=db_client, dry_run=False)
    assert len(extracted) == 1
    assert db_client.upload_notice_and_images.call_args.kwargs["pdf_bytes"] is None


def test_baanknet_map_structured_record():
    """Verify BaanknetScraper._map_structured_record maps Elasticsearch _source fields cleanly."""
    from scrapers.baanknet_scraper import BaanknetScraper

    item = {
        "propertyDetailId": 98765,
        "bankName": "Indian Bank",
        "assetCategory": "Residential",
        "propertyType": "Flat",
        "propertyPossessionType": "Physical",
        "borrowerAddress": "Flat 2B, S.F. No. 55/2, Velachery",
        "districtName": "Chennai",
        "stateName": "Tamil Nadu",
        "reservePrice": "4500000",
        "emdAmount": "450000",
        "auctionStartTime": "2026-12-28T11:00:00",
        "builtUpArea": 1200,
        "measurementAbb": "Sq.ft",
    }
    mapped = BaanknetScraper._map_structured_record(item, ["https://cdn.baanknet.com/a.jpg"])
    assert mapped is not None
    assert mapped["bank_name"] == "Indian Bank"
    assert mapped["asset_category"] == "FLAT_APARTMENT"
    assert mapped["survey_numbers"] == ["55/2"]
    assert mapped["reserve_price_inr"] == 4500000
    assert mapped["bidding_portal_url"] == "https://baanknet.com/property-detail/98765"


@pytest.mark.asyncio
async def test_base_scraper_download_file_rejects_non_pdf(tmp_path, monkeypatch):
    """Verify BaseScraper.download_file rejects HTML responses and oversized files, and blocks private IPs."""
    import httpx
    from scrapers.bank_notice_crawler import BankNoticeCrawler
    from scrapers.base_scraper import validate_public_http_url

    with pytest.raises(ValueError):
        validate_public_http_url("http://127.0.0.1/secret.pdf")
    with pytest.raises(ValueError):
        validate_public_http_url("http://169.254.169.254/latest/meta-data/")

    monkeypatch.setattr(
        "scrapers.base_scraper.socket.getaddrinfo",
        lambda host, port: [(2, 1, 6, "", ("93.184.216.34", 0))],
    )

    def handler(request):
        if "rebind" in str(request.url):
            fake_stream = type("S", (), {"get_extra_info": lambda self, k: ("127.0.0.1", 443) if k == "server_addr" else None})()
            return httpx.Response(200, content=b"%PDF-1.4 secret", extensions={"network_stream": fake_stream})
        if "oversized" in str(request.url):
            return httpx.Response(200, content=b"%PDF-1.4 " + b"x" * 100)
        return httpx.Response(200, content=b"<html><body>Access Denied</body></html>")

    crawler = BankNoticeCrawler(tmp_dir=str(tmp_path))
    crawler._http_client = httpx.AsyncClient(transport=httpx.MockTransport(handler))

    assert await crawler.download_file("https://example.com/notice.pdf", source_tag="test") is None
    assert await crawler.download_file("https://example.com/oversized.pdf", source_tag="test", max_bytes=20) is None
    assert await crawler.download_file("https://example.com/rebind.pdf", source_tag="test") is None
    await crawler._http_client.aclose()


def test_filter_bank_targets_and_possession_unknown():
    """Verify single-portal target filtering and PossessionType.UNKNOWN fallback."""
    from ocr_pipeline.opensource_extractor import OpenSourceAuctionExtractor
    from ocr_pipeline.pdf_router import RoutedDocument
    from scrapers.bank_notice_crawler import DEFAULT_BANK_TARGETS, filter_bank_targets

    sbi_only = filter_bank_targets("sbi")
    assert len(sbi_only) == 1
    assert sbi_only[0]["bank_name"] == "State Bank of India"
    assert len(filter_bank_targets("all")) == len(DEFAULT_BANK_TARGETS)

    routed = RoutedDocument(
        route=RoutePath.DIGITAL_TEXT,
        mime_type="text/plain",
        text_content="CANARA BANK SALE NOTICE\nS.F. No. 12/1, Salem\nReserve Price: Rs. 20,00,000\n",
    )
    batch = OpenSourceAuctionExtractor().extract(routed)
    assert len(batch.properties) == 1
    assert batch.properties[0].possession_type == PossessionType.UNKNOWN


@pytest.mark.asyncio
async def test_bank_notice_crawler_anchor_matching(tmp_path, monkeypatch):
    """Verify BankNoticeCrawler filters SARFAESI PDF anchors and closes page.context."""
    from unittest.mock import AsyncMock, MagicMock
    from scrapers.bank_notice_crawler import BankNoticeCrawler

    monkeypatch.setattr(
        "scrapers.base_scraper.socket.getaddrinfo",
        lambda host, port: [(2, 1, 6, "", ("93.184.216.34", 0))],
    )

    pdf_anchor = MagicMock()
    pdf_anchor.get_attribute = AsyncMock(return_value="/docs/sarfaesi_notice_2026.pdf")
    pdf_anchor.inner_text = AsyncMock(return_value="E-Auction Sale Notice")

    junk_anchor = MagicMock()
    junk_anchor.get_attribute = AsyncMock(return_value="/about-us.html")
    junk_anchor.inner_text = AsyncMock(return_value="About Us")

    mock_ctx = MagicMock()
    mock_ctx.close = AsyncMock()
    mock_page = MagicMock()
    mock_page.context = mock_ctx
    mock_page.goto = AsyncMock()
    mock_page.query_selector_all = AsyncMock(return_value=[junk_anchor, pdf_anchor])
    mock_page.close = AsyncMock()

    fake_pdf = tmp_path / "sbi_123.pdf"
    fake_pdf.write_bytes(b"%PDF-1.4\n")

    crawler = BankNoticeCrawler(
        targets=[{"key": "sbi", "bank_name": "State Bank of India", "url": "https://sbi.bank.in", "link_pattern": r"sarfaesi.*\.pdf$"}],
        tmp_dir=str(tmp_path),
    )
    crawler.new_page = AsyncMock(return_value=mock_page)
    crawler.polite_sleep = AsyncMock()
    crawler.download_file = AsyncMock(return_value=fake_pdf)

    items = [item async for item in crawler.scrape()]
    assert len(items) == 1
    assert items[0]["pdf_url"] == "https://sbi.bank.in/docs/sarfaesi_notice_2026.pdf"
    mock_page.close.assert_awaited_once()
    mock_ctx.close.assert_awaited_once()


def test_scrape_run_tracker_lifecycle():
    """Verify ScrapeRunTracker start_run, update_progress, and finish_run."""
    from unittest.mock import MagicMock
    from database.supabase_client import AuctionDatabaseClient, ScrapeRunTracker

    db = AuctionDatabaseClient(dry_run=True)
    db.dry_run = False
    mock_client = MagicMock()
    insert_exec = MagicMock()
    insert_exec.data = [{"id": "run-uuid-1"}]
    mock_client.table.return_value.insert.return_value.execute.return_value = insert_exec
    db.client = mock_client

    tracker = ScrapeRunTracker(db_client=db, trigger_source="cli", portal="sbi")
    assert tracker.start_run() == "run-uuid-1"
    tracker.update_progress(listings_scraped=5, listings_skipped=1, source_results={"bank_crawler": {"scraped": 5}})
    tracker.finish_run(status="completed", listings_scraped=5, listings_skipped=1)

    update_calls = mock_client.table.return_value.update.call_args_list
    assert len(update_calls) == 2
    assert update_calls[1][0][0]["status"] == "completed"


@pytest.mark.asyncio
async def test_site_guard_detects_waf_captcha_and_login_wall():
    """Verify inspect_page_access detects 403 WAF blocks, CAPTCHA widgets, login walls, and XHR blocks."""
    from unittest.mock import AsyncMock, MagicMock
    from scrapers.site_guard import inspect_page_access, inspect_xhr_status

    # 1. Cloudflare 403 block
    page = MagicMock()
    page.url = "https://example.bank.in/"
    page.evaluate = AsyncMock(return_value={"title": "Just a moment...", "textLength": 120, "captcha": [], "passwordField": False})
    page.context.cookies = AsyncMock(return_value=[])
    resp = MagicMock()
    resp.status = 403
    resp.headers = {"cf-ray": "abc123", "server": "cloudflare"}
    res = await inspect_page_access(page, resp, requested_url="https://example.bank.in/")
    assert res["verdict"] == "blocked"
    assert "Cloudflare" in res["protection"]

    # 2. Login wall redirect
    page.url = "https://example.bank.in/auth/login"
    page.evaluate = AsyncMock(return_value={"title": "Sign In", "textLength": 400, "captcha": [], "passwordField": True})
    resp.status = 200
    resp.headers = {}
    res_login = await inspect_page_access(page, resp, requested_url="https://example.bank.in/notices")
    assert res_login["verdict"] == "login_required"

    # 3. XHR 429 block
    xhr_block = inspect_xhr_status(429, "https://baanknet.com/api/v1/property/detail/property-filter")
    assert xhr_block is not None and xhr_block["verdict"] == "blocked"


@pytest.mark.asyncio
async def test_bank_crawler_records_blocked_status_and_baanknet_xhr_block(tmp_path):
    """Verify BankNoticeCrawler records 'blocked' per target and BaanknetScraper raises on XHR 429."""
    from unittest.mock import AsyncMock, MagicMock
    from scrapers.baanknet_scraper import BaanknetScraper
    from scrapers.bank_notice_crawler import BankNoticeCrawler, get_supported_bank_portals
    from scrapers.base_scraper import DEFAULT_HEADERS
    from scrapers.site_guard import PortalAccessError

    assert "Linux" in DEFAULT_HEADERS["User-Agent"]
    assert DEFAULT_HEADERS["Sec-Ch-Ua-Platform"] == '"Linux"'
    assert {"canara", "iob", "sbi", "c1"}.issubset(set(get_supported_bank_portals()))

    mock_ctx = MagicMock()
    mock_ctx.close = AsyncMock()
    mock_page = MagicMock()
    mock_page.context = mock_ctx
    mock_page.url = "https://sbi.bank.in"
    mock_page.evaluate = AsyncMock(return_value={"title": "Access Denied", "textLength": 100, "captcha": [], "passwordField": False})
    mock_page.close = AsyncMock()
    resp = MagicMock()
    resp.status = 403
    resp.headers = {"server": "cloudflare", "cf-ray": "123"}
    mock_page.goto = AsyncMock(return_value=resp)

    crawler = BankNoticeCrawler(
        targets=[{"key": "sbi", "bank_name": "State Bank of India", "url": "https://sbi.bank.in"}],
        tmp_dir=str(tmp_path),
    )
    crawler.new_page = AsyncMock(return_value=mock_page)
    items = [item async for item in crawler.scrape()]
    assert items == []
    assert crawler.target_results["sbi"]["status"] == "blocked"
    assert crawler.target_results["sbi"]["http_status"] == 403

    # Baanknet XHR 429
    scraper = BaanknetScraper(tmp_dir=str(tmp_path))
    xhr_resp = MagicMock()
    xhr_resp.url = "https://baanknet.com/api/v1/property/detail/property-filter"
    xhr_resp.status = 429
    xhr_resp.headers = {"content-type": "application/json"}
    await scraper._handle_response(xhr_resp)
    assert scraper._xhr_block is not None
    assert scraper._xhr_block["status"] == 429

    ok_page = MagicMock()
    ok_page.context = mock_ctx
    ok_page.url = "https://baanknet.com/property-listing"
    ok_page.evaluate = AsyncMock(return_value={"title": "Baanknet", "textLength": 5000, "captcha": [], "passwordField": False})
    ok_page.query_selector = AsyncMock(return_value=None)
    ok_page.close = AsyncMock()
    ok_resp = MagicMock()
    ok_resp.status = 200
    ok_resp.headers = {}
    ok_page.goto = AsyncMock(return_value=ok_resp)
    scraper.new_page = AsyncMock(return_value=ok_page)
    scraper.polite_sleep = AsyncMock()

    with pytest.raises(PortalAccessError) as exc_info:
        async for _ in scraper.scrape():
            pass
    assert exc_info.value.status == "blocked"
    assert exc_info.value.http_status == 429
