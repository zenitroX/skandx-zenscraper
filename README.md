# Skandx Zenscraper

Zenscrape 2.0 is the scraper engine for this repo. It provides a visual template
editor, saved login sessions, proxy configuration, bank notice OCR, run history,
and JSON or CSV exports.

The current Skandx backend can still dispatch `.github/workflows/scrape.yml` with
`portal`, `run_id`, and `trigger_source`. The workflow runs the assigned Zenscrape
template through the API, records progress in the existing Supabase `scrape_runs`
row, and inserts eligible results as pending drafts. On a repeated event it
preserves the existing row, including staff edits and publication status.

## Run and verify

- Start the panel and API locally with `docker compose up --build`. Access the app
  on port 8000.
- Run the workflow tests with `python -m pytest tests` from the repository root.
  Install `requirements-workflow.txt` and pytest first.
- Run the app tests from `backend/` after installing its requirements and
  Playwright Chromium. Build the panel with `npm ci` and `npm run build` in
  `frontend/`.
- Production Compose is pinned to a loopback port for use behind HTTPS. Set
  `POSTGRES_PASSWORD`, `ZS_SECRET_KEY`, and `ZS_API_KEY` from
  `.env.production.example`. Keep the app data and PostgreSQL volumes between
  releases.

See the [replacement and release plan](docs/REPLACEMENT_PLAN.md) for the
compatibility workflow settings, cutover checks, and rollback procedure.
