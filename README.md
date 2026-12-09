# SKANDX Scraper & OCR Pipeline (`scraper/`)

Standalone Python + Playwright + open-source PDF/OCR ingestion service that crawls bank & SARFAESI auction portals, extracts structured property details, deduplicates media/documents, and upserts records into Supabase.

## Features
- **Portals:** Baanknet (`baanknet_scraper.py`), SBI / Canara / IOB / C1 India (`bank_notice_crawler.py`)
- **PDF & OCR:** PyMuPDF (`pymupdf`), `pdfplumber`, and `rapidocr-onnxruntime` (`ocr_pipeline/`)
- **Deduplication & Sync:** SHA-256 document/media deduplication and `auction_event_hash` conflict-safe upserts (`database/supabase_client.py`). Re-scraping an existing event only refreshes provenance (`content_sha256`, `notice_pdf_url`, `last_source_confirmed_at`) and, while the row is still in its initial review state, backfills blank columns; admin edits, media in `raw_extracted_json`, verification and status are never overwritten
- **Scheduling:** Runs via GitHub Actions (`.github/workflows/scrape.yml`) or CLI (`main.py`)

## Local Setup & Usage
```bash
pip install -r requirements.txt
playwright install chromium --with-deps

# Run scheduled/manual scrape
python main.py --mode scrape --portal all
```

## Tests
```bash
pytest tests/test_pipeline.py -v
```

## Environment Variables
Create `scraper/.env` from `.env.example`:
- `SUPABASE_URL` — Supabase project URL
- `SUPABASE_SERVICE_ROLE_KEY` (or `SUPABASE_KEY`) — Service-role key for writing `auction_properties` and `scrape_runs`
- `SCRAPE_STATE` — Target state filter (defaults to `Tamil Nadu`)

## Structure
- `main.py` — CLI & workflow entrypoint
- `scrapers/` — Portal crawlers (`baanknet_scraper.py`, `bank_notice_crawler.py`, `base_scraper.py`)
- `ocr_pipeline/` — Document routing, image compression, and text/regex extraction
- `models/` — Pydantic schemas & Indian unit/currency parsers (`auction_schema.py`)
- `database/` — Fingerprinting & Supabase client (`fingerprint.py`, `supabase_client.py`)
- `.github/workflows/scrape.yml` — Standalone GitHub Actions cron/dispatch workflow
