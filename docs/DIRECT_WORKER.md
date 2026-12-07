# Direct Skandx scraper worker

The current Skandx frontend continues to call the Render API. In direct mode, that API queues a job in Supabase. This worker calls the existing AWS Zenscrape API, imports eligible pending drafts, and updates the same `scrape_runs` record the admin screen reads. GitHub is outside the running scrape path.

## Test the path

1. Deploy the matching backend branch to a test Render service and apply its `009_direct_scrape_worker.sql` migration to an isolated Supabase project. Point the test backend and worker at that project.
2. Put the worker's Supabase credentials, existing Zenscrape HTTPS origin and API key, and `SKANDX_ZENSCRAPE_TEMPLATES` in a server-side env file. For example, use `{"c1":5}` only if 5 is the verified template ID on that scraper. Keep the scraper template's native schedule off for sources managed by the worker.
3. Start only the worker with `docker compose --env-file WORKER_ENV -p skandx-worker -f docker-compose.worker.yml up -d --build`. This Compose project uses the existing scraper API and does not launch a second scraper.
4. Set `SKANDX_SCRAPE_DISPATCH_MODE=direct_worker` on the test Render backend and click **Run Scraper** with C1 India selected. Verify the existing admin screen shows completion and any eligible drafts land in Supabase. Run it twice to check deduplication. Verify that a worker restarted after recording a Zenscrape run ID polls that run, and that an interrupted launch without a recorded ID is held for investigation.

## Production switch

Apply the additive queue migration, start the worker with scheduling disabled, and set direct dispatch on Render. Verify one manual run. Then disable the GitHub scrape schedule and turn on `SKANDX_DIRECT_SCHEDULE_ENABLED=true` on the worker. Configure a verified portal in Skandx's scheduler before enabling it. All and Banks require a complete template mapping.

For rollback, turn off the direct worker schedule before restoring the previous schedule owner. Remove the Render dispatch mode setting to return manual triggers to the existing GitHub dispatcher. Resolve any queued direct jobs before stopping the worker.
