from types import SimpleNamespace

import pytest

import direct_worker


@pytest.mark.parametrize(("checkpoint", "expected_status", "starts", "waits"), [
    ({}, "completed", [5], [42]),
    ({"status": "running", "zenscrape_run_id": 17}, "completed", [], [17]),
    ({"status": "starting"}, "failed", [], []),
])
def test_worker_starts_or_resumes_without_duplicate_launch(
    monkeypatch, checkpoint, expected_status, starts, waits,
):
    launched, polled, saved = [], [], []
    api = SimpleNamespace(
        start=lambda template: launched.append(template) or 42,
        wait=lambda run: polled.append(run) or [],
    )
    database = SimpleNamespace(client=None)
    job = {"id": "fixture", "portal": "c1", "zenscrape_template_id": 5, "source_results": {"c1": checkpoint}}
    monkeypatch.setattr(direct_worker, "update_run", lambda _client, _job, fields: saved.append(fields))

    direct_worker.process_job(database, api, job)

    assert launched == starts
    assert polled == waits
    assert saved[-1]["status"] == expected_status
    assert saved[-1]["worker_token"] is None
    if launched:
        assert saved[-2]["source_results"]["c1"]["zenscrape_run_id"] == 42
