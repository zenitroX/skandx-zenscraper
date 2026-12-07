# Direct Skandx scraper worker

The current Skandx frontend continues to call the Render API. In direct mode, that API queues a job in Supabase. This worker calls the existing AWS Zenscrape API, imports eligible pending drafts, and updates the same `scrape_runs` record the admin screen reads. GitHub is outside the running scrape path.

## Test the path

1. Deploy the matching backend and frontend branches to staging and apply backend migrations 009 and 010 to an isolated Supabase project. Point the test backend and worker at that project.
2. Put the worker's Supabase credentials, existing Zenscrape HTTPS origin and API key in a server-side env file. Give the backend the same `ZENSCRAPE_URL` and `ZENSCRAPE_API_KEY` so it can read the template catalog. Keep Zenscrape's own schedule off for templates managed by Skandx.
3. Start only the worker with `docker compose --env-file WORKER_ENV -p skandx-worker -f docker-compose.worker.yml up -d --build`. This Compose project uses the existing scraper API and does not launch a second scraper.
4. Set `SKANDX_SCRAPE_DISPATCH_MODE=direct_worker` on the test Render backend. In the admin Crawler screen, select a template by name and click **Run Scraper**. Verify completion, pending drafts and repeat-import deduplication. Import another template in Zenscrape and use **Refresh templates** to verify it appears without restarting the worker.

## Production switch

Apply both additive migrations, start the worker with scheduling disabled, and set direct dispatch on Render. Verify one manual run. Then disable the GitHub scrape schedule, select a template in Skandx's schedule screen, and turn on `SKANDX_DIRECT_SCHEDULE_ENABLED=true` on the worker. Direct jobs queued before migration 010 without a selected template fail with an instruction to submit a new run.

For rollback, turn off the direct worker schedule before restoring the previous schedule owner. Remove the Render dispatch mode setting to return manual triggers to the existing GitHub dispatcher. Resolve any queued direct jobs before stopping the worker.
