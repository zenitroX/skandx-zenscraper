"""Consume the Skandx queue and import results from an existing Zenscrape API."""

from datetime import datetime, timezone
import logging
import os
import time

from database.supabase_client import AuctionDatabaseClient
from workflow_bridge import ScraperAPI, import_export
from staff_candidates import stage_export

logger = logging.getLogger(__name__)


def update_run(client, job, fields):
    rows = (
        client.table("scrape_runs").update(fields)
        .eq("id", job["id"]).eq("worker_token", job["worker_token"]).eq("status", "running")
        .gt("worker_lease_until", datetime.now(timezone.utc).isoformat()).execute().data
    )
    if not rows:
        raise RuntimeError("The scrape worker lost its lease.")


def process_job(database, api, job):
    results = dict(job.get("source_results") or {})
    summary = None

    def save():
        update_run(database.client, job, {
            "source_results": results,
            "listings_scraped": sum(result.get("scraped", 0) for result in results.values()),
            "listings_skipped": sum(result.get("skipped", 0) for result in results.values()),
        })

    try:
        selected = job.get("zenscrape_template_id")
        if type(selected) is not int or selected < 1:
            raise ValueError("Choose a Zenscrape template and queue a new run.")
        templates = [(job["portal"], selected)]
        for portal, template_id in templates:
            previous = results.get(portal, {})
            if previous.get("status") in ("completed", "failed"):
                continue
            run_id = previous.get("zenscrape_run_id")
            if previous.get("status") == "starting" and not run_id:
                results[portal] = {"status": "failed", "error": "Launch interrupted. Check Zenscrape run history."}
                save()
                continue
            if not run_id:
                results[portal] = {"status": "starting"}
                save()
                try:
                    run_id = api.start(template_id)
                except (OSError, ValueError, RuntimeError) as error:
                    results[portal] = {"status": "failed", "error": str(error)}
                    save()
                    continue
                results[portal] = {"status": "running", "zenscrape_run_id": run_id}
                save()
            try:
                rows = api.wait(run_id)
                if os.getenv("SKANDX_STAFF_CANDIDATES_ENABLED", "false").lower() == "true":
                    results[portal] = stage_export(database.client, job, run_id, rows)
                else:
                    results[portal] = import_export(database, portal, run_id, rows)
            except (OSError, ValueError, RuntimeError) as error:
                results[portal] = {"status": "failed", "zenscrape_run_id": run_id, "error": str(error)}
            save()
    except ValueError as error:
        summary = str(error)
    if not summary and any(result.get("status") == "failed" for result in results.values()):
        summary = "One or more sources failed. Inspect the source run results."
    update_run(database.client, job, {
        "status": "failed" if summary else "completed",
        "finished_at": datetime.now(timezone.utc).isoformat(),
        "error_summary": summary, "worker_token": None, "worker_lease_until": None,
    })


def main():
    logging.basicConfig(level=logging.INFO)
    database = AuctionDatabaseClient()
    if not database.client:
        raise ValueError("Configure the worker's Supabase credentials.")
    origin, key = os.environ["ZENSCRAPE_URL"], os.environ["ZENSCRAPE_API_KEY"]
    ScraperAPI(origin, key)  # Validate the origin before claiming work.
    run_schedule = os.getenv("SKANDX_DIRECT_SCHEDULE_ENABLED", "false").lower() == "true"

    while True:
        try:
            jobs = database.client.rpc("claim_direct_scrape_run", {"run_schedule": run_schedule}).execute().data
            if jobs:
                process_job(database, ScraperAPI(origin, key), jobs[0])
                continue
        except Exception as error:
            logger.warning("Direct scrape worker attempt failed (%s)", type(error).__name__)
        time.sleep(10)


if __name__ == "__main__":
    main()
