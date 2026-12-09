# Production scraper replacement

The `ram` branch replaces the Python batch crawler with Zenscrape 2.0 at the repo root. The three existing workflow inputs and Supabase run status stay compatible with the production Skandx backend and frontend. This branch has a verification workflow. Production deployment is a separate release step.

## 1. Prepare the scraper and workflow

1. Build the image from `ram` and deploy it to a test host with separate app and PostgreSQL volumes. Configure HTTPS and verify `/api/health`. The image and Compose files use this repository's settings.
2. Import the templates from [the template directory](templates/). Treat template IDs as deployment-specific. Keep their built-in schedules disabled because `scrape.yml` owns the existing Supabase-backed schedule.
3. In the scraper repository, set the `ZENSCRAPE_URL` variable to the deployed HTTPS origin and the `ZENSCRAPE_API_KEY` secret to the deployed service's `ZS_API_KEY`. Set `SKANDX_ZENSCRAPE_TEMPLATES` to a JSON object mapping portal keys to verified template IDs. Keep the existing Supabase credentials for run tracking and draft writes.
4. On the test deployment, use an isolated Supabase project and run `python workflow_bridge.py --portal c1 --run-id TEST_RUN_ID --trigger-source admin_api` with staging credentials. Confirm the corresponding `scrape_runs` row updates. The GitHub scrape workflow runs only from `main`. The bridge rejects an unmapped portal, and `all` and `banks` require complete mappings.

## 2. Verify the release

| Check | Expected result |
| --- | --- |
| Run Bankeauctions and one PDF-heavy source | Zenscrape exports the results. Skandx receives a pending draft with the verified reserve, EMD, auction time where present, and original notice and listing links. |
| Repeat an import | The existing event keeps its stored fields and publication status. The workflow reports duplicates and incomplete rows in the run history. |
| Review media parity | Exported image and notice URLs survive the handoff. Verify whether any source still needs the old Supabase Storage upload and compression behavior. The bridge carries existing URLs and does not download and re-upload them. |
| Verify Baanknet and eAuctionsIndia | Baanknet's included template is a bounded pilot. eAuctionsIndia needs a verified template. Complete their coverage checks or explicitly choose a supported source schedule before release. |
| Validate the current admin workflow | The existing Run Scraper button dispatches the workflow, run status is visible, and the current admin review screen can publish an eligible draft. |

## 3. Switch and roll back

Record the last batch-crawler commit, current schedule settings, and previous scraper configuration before release. Deploy the verified Zenscrape image and switch the GitHub workflow and its template mapping together. Keep one scheduler for each source. If smoke checks fail, restore the previous workflow and schedule configuration through the recorded revision. Leave persistent application data attached to the corresponding deployment.
