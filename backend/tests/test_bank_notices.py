import asyncio
from pathlib import Path
from types import SimpleNamespace

import pymupdf
import pytest

from app.bank_notices import _candidate, _validate_url, collect_notices
from app.extractor import _noop
from app.notice_parser.extractor import _parse_inr_amount
from app.schemas import TemplateIn

NOTICE_URL = "https://bank.sbi/notice.pdf"


def test_baanknet_catalog_pilot_is_limited_to_the_public_catalog():
    template = Path(__file__).resolve().parents[2] / "docs/templates/Baanknet-Tamil-Nadu-Pilot.json"
    spec = TemplateIn.model_validate_json(template.read_text(encoding="utf-8"))
    assert spec.detail.baanknet_catalog
    assert not spec.schedule_enabled
    with pytest.raises(ValueError, match="Baanknet property catalog"):
        TemplateIn.model_validate({**spec.model_dump(), "url": "https://example.org/property-listing"})


def test_collect_notices_accepts_a_pdf_name_followed_by_a_document_id(monkeypatch):
    url = (
        "https://www.canarabank.bank.in/documents/20126/1162957/Sale%2BNotice.pdf/"
        "65a8532b-cb9a-71f3-fc21-bfbf8909f4e2?version=1.0"
    )
    data = make_pdf("SARFAESI notice with incomplete fields")
    monkeypatch.setattr("app.bank_notices._fetch_document", lambda *_: (data, "application/pdf"))
    rows = asyncio.run(collect_notices(
        "https://www.canarabank.bank.in/pages/tamil-nadu",
        SimpleNamespace(link_field="notice_url", max_items=1),
        [{"notice_url": url}], [], _noop,
    ))
    assert rows[0]["source_pdf_url"] == url


def test_baanknet_notice_accepts_only_the_document_cdn_path():
    document = (
        "https://cdn.baanknet.com/Production/Application-Documents/"
        "Generic-Instance/Property/Documents/2024/08/31/192653/188754.pdf"
    )
    _validate_url(document, "baanknet.com")
    for url, host in [
        (document, "bank.sbi"),
        ("https://cdn.baanknet.com/other.pdf", "baanknet.com"),
        (document.replace("https:", "http:", 1), "baanknet.com"),
        (document.replace(".com/", ".com.example.org/", 1), "baanknet.com"),
    ]:
        with pytest.raises(ValueError):
            _validate_url(url, host)


def make_pdf(text):
    with pymupdf.open() as pdf:
        pdf.new_page().insert_text((30, 40), text)
        return pdf.tobytes()


def test_overlong_pdf_keeps_source_for_manual_review():
    with pymupdf.open() as pdf:
        for _ in range(11):
            pdf.new_page()
        row, issue = _candidate(pdf.tobytes(), "application/pdf", NOTICE_URL, "Auction notice")
    assert row["source_pdf_url"] == NOTICE_URL
    assert "11 pages" in issue
    assert "auction_date" not in row


def test_notice_extracts_source_values():
    data = make_pdf("""SARFAESI Sale Notice. State Bank of India.
Coimbatore District Survey No 220/5
Reserve Price: INR 3450000
EMD: INR 345000
Auction Date: 12-12-2026
Auction Time: 11:00 AM
This document is issued by the authorized officer for the sale of an immovable
property pursuant to the SARFAESI Act. Refer to this notice for the conditions
of sale and for inspection of the secured asset prior to submission of bids.
The secured creditor reserves the right to cancel the sale as provided by law.""")
    row, issue = _candidate(data, "application/pdf", NOTICE_URL, "SBI auction")
    assert issue is None
    assert row["source_pdf_url"] == NOTICE_URL
    assert row["auction_date"] == "2026-12-12T11:00:00+05:30"
    assert row["reserve_price_inr"] == 3450000
    assert row["emd_amount_inr"] == 345000


def test_partial_notices_are_retained_and_deduplicated(monkeypatch):
    data = make_pdf("SARFAESI notice with incomplete fields")
    fetched = []
    def fetch(url, host):
        fetched.append(url)
        return data, "application/pdf"

    monkeypatch.setattr("app.bank_notices._fetch_document", fetch)
    detail = SimpleNamespace(link_field="notice_url", max_items=3)
    warnings = []
    rows = asyncio.run(collect_notices(
        "https://bank.sbi/notices", detail,
        [{"notice_url": NOTICE_URL, "source_listing_url": "https://bank.sbi/auction/1"},
         {"notice_url": "https://bank.sbi/documents/39129/abc?t=Sale+Notice.pdf"}],
        warnings, _noop,
    ))
    assert len(fetched) == 2
    assert len(rows) == 1
    assert rows[0]["source_pdf_url"] == NOTICE_URL
    assert rows[0]["source_listing_url"] == "https://bank.sbi/auction/1"
    assert "auction_date" not in rows[0]
    assert "reserve_price_inr" not in rows[0]
    assert any("needs manual review" in warning for warning in warnings)


def test_ocr_punctuation_is_not_parsed_as_money():
    assert _parse_inr_amount("EMD: ,", ("emd",)) is None
    assert _parse_inr_amount("EMD: INR 3,45,000.00", ("emd",)) == 345000


def test_sbi_uses_property_address_and_labeled_auction_time():
    data = make_pdf("""SARFAESI Sale Notice of State Bank of India.
Chennai District borrower office Survey No.23.
The property will be sold on 15.12.2026 under the provisions of the Act.
DESCRIPTION OF PROPERTY/IES:
Factory building situated at No.74 Thuvarasi Village, Tirunelveli District.
Survey No.19 and Survey No.20 are included in the factory property.
Encumbrances: refer to the full notice and the bank's terms of sale.
DATE OF E-AUCTION 18.12.2026
RESERVE PRICE Rs.7,14,00,000/-
EMD Rs.71,40,000/-
INSPECTION OF PROPERTIES 07.12.2026 between 9:00 am and 4:00 pm
TIME OF E-AUCTION : 11:00 am to 04:00 pm
""")
    row, issue = _candidate(data, "application/pdf", NOTICE_URL, "SBI auction")
    assert row["district"] == "Tirunelveli"
    assert row["village_or_locality"] == "Thuvarasi Village"
    assert row["asset_reference"] == "19, 20"
    assert row["reserve_price_inr"] == 71400000
    assert row["emd_amount_inr"] == 7140000
    assert row["auction_date"] == "2026-12-18T11:00:00+05:30"
    assert "2026-12-15" in issue

def test_batch_counts_source_and_continues_after_checked_notices(monkeypatch):
    links = [{"notice_url": f"https://bank.sbi/{index}.pdf"} for index in range(1, 59)]
    checked = {link["notice_url"] for link in links[:10]}
    failed_url = links[10]["notice_url"]
    next_url = links[11]["notice_url"]
    summary = {}
    batch = {"history": (checked, {failed_url: 25}), "summary": summary, "checked_urls": [], "failed_urls": []}
    detail = SimpleNamespace(link_field="notice_url", max_items=10)
    fetched = []

    def fetch(url, host):
        fetched.append(url)
        return url.encode(), "application/pdf"

    monkeypatch.setattr("app.bank_notices._fetch_document", fetch)
    monkeypatch.setattr("app.bank_notices._candidate", lambda data, mime, url, title: ({"auction_id": url}, None))
    rows = asyncio.run(collect_notices("https://bank.sbi/notices", detail, links, [], _noop, batch=batch))
    assert fetched[0] == next_url and failed_url not in fetched and not checked.intersection(fetched)
    assert len(rows) == len(fetched) == 10
    assert summary == {"total": 58, "checked": 20, "remaining": 38, "attempted": 10, "failed": 0}
