# Zenscrape template building and import guide

Use this guide to request, build, and test a reusable Zenscrape template. A template describes where to start, what to read, and how to follow the results. Once it is saved, staff can run it without reselecting the fields.

## Where each part runs

| Part | Role |
|---|---|
| Zenscrape | Opens sources in a browser, stores templates and run history in its own PostgreSQL, and exports JSON and CSV. |
| Skandx GitHub workflow | Starts the mapped template using the scraper API and records compatible run status for the admin desk. |
| Supabase | Stores pending drafts, published listings, and Skandx scrape run summaries. |

Creating or importing a template makes it available in Zenscrape. Add its ID to the portal mapping only after it passes source verification. See the [replacement plan](REPLACEMENT_PLAN.md) for the mapping and scheduling settings.

## What to send when you want a new template

Send this guide with the answers below. Multiple sample links help distinguish a stable page layout from a special case.

| Item | What to provide |
|---|---|
| Starting URL | The public results page or the exact detail page. |
| Scope | A single listing or a reusable bulk search. |
| Filters | State, districts, property types, auction status, date range, or other criteria. Say whether each filter is required and how to handle uncertain matches. |
| Examples | Two or three matching detail URLs, any public notice links, and one example that should be excluded. |
| Output | Required and optional fields, date timezone, currency, and the unique ID to use for deduplication. |
| Run limits | How many pages or listings to process per run and whether the run is manual or scheduled. |
| Destination | JSON or CSV export, or integration with SKANDX. |
| Access | Say if a login is required. Save it in Zenscrape and select it in the editor. Keep passwords and API keys out of the request and the template file. |

Example request

> Build a bulk template for this public auction results URL. Include upcoming residential property auctions in Tamil Nadu. Capture the event ID, bank, address, reserve price, EMD, auction start in IST, submission deadline, original listing URL, and direct notice PDF when available. Start with two pages and flag records when their state cannot be confirmed. Deliver one importable JSON file and show a sample output row.

## Build and verify a template

1. **Open representative pages.** Check where each field appears, whether results load after the page opens, and whether the site exposes a real detail link or a notice. Use the source site's public search controls or an authorized saved login.
2. **Choose the extraction scope.** A single-page template extracts one row from the opening URL. A bulk template sets a list selector for each repeated card or table row. Use item scope for values inside that row and page scope for values shared by the page.
3. **Choose stable selectors.** Prefer semantic classes, IDs, data attributes, or label-based selectors over positions that change between listings. Use a visible result selector in the wait setting when the page loads results asynchronously.
4. **Configure filters and pagination.** Prefer a public URL that preserves the chosen filters. If a filter exists only as an interactive control, it may require a scraper code change rather than a JSON template alone. Confirm the filter stays active on the next page. Begin with a short page limit.
5. **Open detail pages when necessary.** For ordinary bulk layouts, extract an actual detail anchor with the href attribute. Use its field name as the detail link field and map the fields on the detail page. Confirm that its event ID matches the index row before relying on the link. Bankeauctions has a dedicated strategy because its public results table uses a separate property ID to construct its detail URLs.
6. **Review the sample output.** Check IDs, links, amounts, date parsing and timezone, missing optional fields, and exclusions. A download link may lead to a ZIP or a landing page. Use the PDF field only for a direct PDF.
7. **Run a small batch.** Check the results and warnings in Runs, export JSON or CSV, and rerun to verify stable identifiers. For SKANDX, confirm the new candidate has a source link and an auction start time before testing staff review.

For Bankeauctions, the current bulk template scans two result pages and verifies detail pages before exporting. The public Tamil Nadu filter was observed returning a row labeled Shivamoga. The Tamil Nadu preset applies the site filter, then checks the property description on the original detail page. Records without a confirmed Tamil Nadu address appear in the run warnings and are held from the SKANDX import. Each batch scans up to two pages. With resume_batches enabled, saved runs continue from the next page and return to page one at the end. The Bankeauctions detail section can limit review to a comma-separated set of cities or districts. An empty city list covers the state. The scraper reuses unchanged index rows checked in the last seven days, and opens changed rows again. The district names used for address checks are based on the [Tamil Nadu government district list](https://www.tn.gov.in/district_list.php).

## Template JSON format

The import accepts one flat JSON object up to 256 KB. It creates a new template and opens its editor. It leaves saved login, proxy, schedule, and webhook unset. Configure those in the destination installation after reviewing the imported template.

| Key | Meaning |
|---|---|
| name | Template name shown in the list. |
| url | Starting HTTP or HTTPS URL. Public HTTPS is preferred. |
| fields | At least one field. Field names must be unique across the list and detail fields. |
| list_selector | CSS selector for repeated results. Use null for a single detail page. |
| wait_for | Optional CSS selector that appears when the results are ready. |
| pagination | Object with type, and the relevant next_selector or url_pattern, plus max_pages. |
| detail | Object with link_field, fields, and max_items when following links. Use null when the starting page contains the data. The default strategy is direct. The Bankeauctions Tamil Nadu preset uses strategy bankeauctions with bankeauctions_state set to tamil_nadu. |

Each field has a name and selector. Use a CSS selector or prefix an XPath element selector with xpath=. The attr value defaults to text and can be html, href, src, or another HTML attribute. Set scope to item or page. Set multiple to true when all matches should be returned as an array. Supported transforms include none, number, integer, regex with a pattern, and india_datetime for source text like 04 Dec 2026 11:00. That time becomes 2026-12-04T11:00:00+05:30.

Pagination types are none, next_button, url_pattern, infinite_scroll, and load_more. For url_pattern, use the literal {page} where the page number belongs. Start with one or two pages and a small detail-page limit to check coverage.

### Importable example for one Bankeauctions listing

Copy this JSON into a file named bankeauctions-244394.json. It targets one known auction detail page and is useful for checking the import button and field mapping.

~~~json
{
  "name": "Bankeauctions event 244394",
  "url": "https://www.bankeauctions.com/immovable-land-and-building-ambattur-243182",
  "list_selector": null,
  "wait_for": ".detl-left",
  "pagination": { "type": "none", "max_pages": 1 },
  "detail": null,
  "fields": [
    {
      "name": "auction_id",
      "selector": "xpath=//div[contains(@class,'detl-left') and normalize-space(.)='Event No. :']/following-sibling::div[1]"
    },
    {
      "name": "property_title",
      "selector": "h1"
    },
    {
      "name": "bank_name",
      "selector": "xpath=//div[contains(@class,'detl-left') and normalize-space(.)='Event Bank/Organisation Name :']/following-sibling::div[1]"
    },
    {
      "name": "reserve_price",
      "selector": "xpath=//div[contains(@class,'detl-left') and normalize-space(.)='Reserve Price :']/following-sibling::div[1]",
      "transform": "number"
    },
    {
      "name": "emd",
      "selector": "xpath=//div[contains(@class,'detl-left') and normalize-space(.)='EMD Amount :']/following-sibling::div[1]",
      "transform": "number"
    },
    {
      "name": "auction_date",
      "selector": "xpath=//div[contains(@class,'detl-left') and normalize-space(.)='Auction Start Date and Time :']/following-sibling::div[1]",
      "transform": "india_datetime"
    },
    {
      "name": "source_listing_url",
      "selector": "link[rel='canonical']",
      "attr": "href"
    },
    {
      "name": "source_pdf_url",
      "selector": "a.b_download[href$='.pdf' i]",
      "attr": "href"
    },
    {
      "name": "auction_documents_url",
      "selector": "a.b_download[href]",
      "attr": "href"
    }
  ]
}
~~~

This event's document link is a ZIP. The expected PDF field is empty. The event number is 244394 even though the listing URL ends in 243182.

## Bankeauctions regions

Start with the [Kerala JSON template](templates/Bankeauctions-Kerala.json). For another region, set the public state filter value in `detail.bankeauctions_region.filter_value`. Set the display name in `expected_state`, enter the accepted district names in `districts`, and use `state_aliases` for alternate spellings. The scraper checks the detail page for location evidence and flags uncertain results for review. Set `detail.bankeauctions_cities` to limit results to specific city or district names reported by the source. Existing Tamil Nadu templates still accept `detail.bankeauctions_state`.

## Import, test, and troubleshoot

1. Sign in to Zenscrape and open **Templates → Import template**. Select the JSON file.
2. In the editor, check the target, fields, wait selector, and pagination. Attach a saved login if it is required.
3. Click **Test** and compare preview rows with the source. Return to **Templates → Run** for the full run. Open **Runs** to inspect warnings and export the result.
4. If SKANDX needs this template, provide its saved ID and source name to the person managing the SKANDX backend. Run one import, check **Imported candidates**, and verify duplicate behavior before changing ongoing operations.

| Symptom | What to check |
|---|---|
| File rejected | Use valid JSON with one object, a name, a URL, and at least one field. Review the backend's field and pagination validation message. |
| Empty rows | Check whether results load dynamically, the wait selector is visible, filters yield results, or the site requires a saved login. |
| Wrong link | Open the link and compare the detail page's event ID. Enquiry buttons and generic homepages are unsuitable verification sources. |
| Wrong auction date | Compare the auction start with the submission deadline. Confirm the source timezone and date format. |
| Blank location | Inspect the detail page or notice. Keep uncertain locations for manual review. |
| Filter results drift after page one | Check the site controls and pagination together and compare sample results across pages. |
| Duplicate candidates | Compare stable event IDs and the source name. SKANDX deduplicates by source and external reference. |
| Changes visible in Zenscrape only | Confirm that SKANDX is configured to use the saved template ID and the expected import mode. |

For implementation details, see [template schemas](../backend/app/schemas.py), [extraction and pagination](../backend/app/extractor.py), and the [project README](../README.md).

## Starting a new installation

Set a unique ZS_SUPERADMIN_PASSWORD of at least 12 characters to create the initial superadmin in an empty database. The password is read from the environment. Existing databases keep their accounts. Set ZS_API_KEY for server-to-server access and keep both settings in your private environment file.

## Zenscrape 3.0 bank notices

Website Templates and Bank Notice Crawler share the template scheduler, run history,
and JSON or CSV exports. In Bank Notice Crawler, add a source and open its editor.
Use Test for a short preview, then Run for a saved run. Source creation leaves the
schedule disabled. The crawler follows direct PDF links and notice-labeled image
links served by the public HTTPS source host. Some sites need a more specific
link selector or a source adapter before they return notices. The importable
notice templates below have scheduling disabled.

| Template | Source and scope |
| --- | --- |
| [SBI notices](templates/SBI-Bank-Notices.json) | SBI sale notices linked from its SARFAESI auction table |
| [Canara Tamil Nadu](templates/Canara-Tamil-Nadu-Notices.json) | Sale documents attached to the bank's Tamil Nadu auction page |
| [IOB e-auctions](templates/IOB-E-Auction-Notices.json) | IOB's auction index, with a stop at each tender detail page to discover PDFs |
| [Baanknet Tamil Nadu pilot](templates/Baanknet-Tamil-Nadu-Pilot.json) | A bounded catalog batch that opens property detail pages and follows their notice links |

The container installs English Tesseract OCR and the Python PDF libraries. For a
non-Docker install, put Tesseract on PATH to read scans. When a document can be
downloaded but its fields cannot be confirmed, the run keeps the original
document link and leaves missing values for manual entry. The current parser is
most reliable with English notices using explicit fields and known Tamil Nadu
districts.

The compatibility workflow inserts eligible results as pending drafts using
Skandx's existing event fingerprint. Incomplete documents remain available in
Zenscrape run history and are counted in the compatibility run summary.
Keep built-in Zenscrape schedules off for templates run by the Skandx workflow.
The Baanknet pilot covers a bounded batch. Verify broader catalog coverage
before including it in the production mapping.
