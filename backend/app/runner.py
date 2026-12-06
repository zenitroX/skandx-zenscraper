"""Executes template runs in the background.

For now runs happen inside the API process. A Redis-backed worker pool can
replace this later without changing the API.
"""

import asyncio
import json
import logging
import random
import urllib.request
from datetime import datetime, timedelta, timezone

from fastapi import HTTPException
from sqlalchemy import select, update

from . import extractor
from .browser import LoginExpired, ScrapeError
from .config import RETRY_BACKOFF_SECONDS, RUN_RETRIES
from .crypto import decrypt_json, encrypt_json
from .db import SessionLocal
from .models import LoginProfile, Run, Template, utcnow
from .profiles import load_state, mark_expired, save_state
from .proxies import resolve
from .schemas import TemplateSpec

log = logging.getLogger(__name__)


async def _send_webhook(url: str, run_id: int, template_id: int, result: dict) -> None:
    try:
        payload = json.dumps({
            "event": "run.completed" if result.get("status") == "done" else "run.failed",
            "run_id": run_id,
            "template_id": template_id,
            "status": result.get("status"),
            "row_count": len(result.get("rows", [])) if result.get("rows") is not None else None,
            "warnings": result.get("warnings", []),
            "error": result.get("error"),
            "timestamp": utcnow().isoformat(),
        }).encode("utf-8")
        req = urllib.request.Request(
            url,
            data=payload,
            headers={"Content-Type": "application/json", "User-Agent": "Zenscrape-Webhook/2.0"},
            method="POST",
        )
        await asyncio.to_thread(urllib.request.urlopen, req, timeout=10)
        log.info("Webhook delivered to %s for run %d", url, run_id)
    except Exception as exc:
        log.warning("Webhook delivery to %s for run %d failed: %s", url, run_id, exc)


async def execute_run(run_id: int) -> None:
    with SessionLocal() as db:
        run = db.get(Run, run_id)
        run.status = "running"
        db.commit()
        template_id = run.template_id
        spec = TemplateSpec.model_validate(run.spec)
        staff_queue = bool(run.spec.get("notice_staff_queue"))

    result: dict = {"status": "failed"}
    try:
        with SessionLocal() as db:
            login_state = load_state(db, spec.login_profile_id)
            proxy = resolve(db, spec.proxy_id, spec.login_profile_id)
        result = await _extract_with_retries(spec, run_id, template_id, login_state, proxy, staff_queue=staff_queue)
    except HTTPException as exc:  # e.g. the login profile was never logged in
        result["error"] = exc.detail
    except Exception as exc:  # never leave a run stuck in "running"
        log.exception("run %s crashed", run_id)
        result["error"] = f"Unexpected error: {exc}"

    webhook_url = None
    with SessionLocal() as db:
        run = db.get(Run, run_id)
        for key, value in result.items():
            setattr(run, key, value)
        run.progress = None
        run.finished_at = utcnow()
        template = db.get(Template, template_id)
        if template and template.webhook_url:
            webhook_url = template.webhook_url
        db.commit()

    if webhook_url:
        asyncio.create_task(_send_webhook(webhook_url, run_id, template_id, result))


def _bankeauctions_batch(spec: TemplateSpec, run_id: int, template_id: int) -> dict:
    if not spec.detail or not spec.detail.resume_batches:
        return {}
    checked_after = datetime.now(timezone.utc) - timedelta(days=7)
    with SessionLocal() as db:
        history = db.scalars(
            select(Run).where(Run.template_id == template_id, Run.id < run_id, Run.status == "done")
            .order_by(Run.id.desc()).limit(25)
        ).all()
    start_page = 1
    cache = {}
    cursor_found = False
    current_spec = spec.model_dump()
    for previous in history:
        if previous.spec != current_spec:
            continue
        if not cursor_found:
            start_page = (previous.site or {}).get("bankeauctions_next_page", 1)
            cursor_found = True
        for row in previous.rows or []:
            event = row.get("auction_id")
            if not event or event in cache or not row.get("source_checked_at"):
                continue
            try:
                checked = datetime.fromisoformat(row["source_checked_at"])
                if checked.tzinfo and checked >= checked_after:
                    cache[event] = row
            except (TypeError, ValueError):
                continue
    return {"start_page": max(1, int(start_page)), "cached_auctions": cache}


def _notice_history(spec: TemplateSpec, run_id: int, template_id: int, staff_queue: bool) -> tuple[set[str], dict[str, int]]:
    checked = set()
    failed = {}
    fields = [field.model_dump() for field in spec.fields]
    pagination = spec.pagination.model_dump()
    with SessionLocal() as db:
        history = db.execute(
            select(Run.id, Run.spec, Run.site, Run.rows).where(
                Run.template_id == template_id, Run.id < run_id, Run.status == "done",
            ).order_by(Run.id).execution_options(yield_per=50)
        )
        for previous_id, previous, site, rows in history:
            detail = previous.get("detail") or {}
            if (detail.get("strategy") != "bank_notice" or previous.get("url") != spec.url
                    or previous.get("list_selector") != spec.list_selector
                    or previous.get("pagination") != pagination or previous.get("fields") != fields
                    or bool(previous.get("notice_staff_queue")) != staff_queue
                    or detail.get("link_field") != spec.detail.link_field):
                continue
            site = site or {}
            if "notice_checked_urls" in site:
                checked.update(site["notice_checked_urls"])
                failed.update({url: previous_id for url in site.get("notice_failed_urls", [])})
            else:
                checked.update(
                    row["source_listing_url"] for row in (rows or []) if row.get("source_listing_url")
                )
    return checked, {url: run_id for url, run_id in failed.items() if url not in checked}


async def _extract_with_retries(
    spec: TemplateSpec, run_id: int, template_id: int, login_state: dict | None, proxy, *, staff_queue=False
) -> dict:
    """Try the run, waiting longer before each retry if the site blocks or fails."""
    using_login = login_state is not None
    batch = _bankeauctions_batch(spec, run_id, template_id)
    if spec.detail and spec.detail.strategy == "bank_notice":
        batch = {"notice_history": _notice_history(spec, run_id, template_id, staff_queue)}

    async def progress(text: str) -> None:
        _set_progress(run_id, text if attempt == 1 else f"{text} (attempt {attempt})")

    for attempt in range(1, RUN_RETRIES + 2):
        state = login_state if using_login else _template_cookies(template_id)
        try:
            rows, warnings, site, new_state = await extractor.extract(
                spec, state, proxy, using_login=using_login, progress=progress, priority="batch", **batch
            )
        except LoginExpired as exc:
            with SessionLocal() as db:
                mark_expired(db, spec.login_profile_id)
            return {"status": "failed", "error": str(exc), "site": exc.site, "attempts": attempt}
        except ScrapeError as exc:
            if exc.site and exc.site.get("blocked") and not using_login:
                _save_template_cookies(template_id, None)  # the site may have flagged these cookies
            if batch or not exc.retryable or attempt > RUN_RETRIES:
                return {"status": "failed", "error": str(exc), "site": exc.site, "attempts": attempt}
            delay = RETRY_BACKOFF_SECONDS * 2 ** (attempt - 1) * random.uniform(1.0, 1.5)
            log.info("run attempt %d failed (%s); retrying in %.0fs", attempt, exc, delay)
            _set_progress(run_id, f"Attempt {attempt} failed ({exc}); retrying in {delay:.0f}s")
            await asyncio.sleep(delay)
            continue

        # Keep the cookies so the next run looks like a returning visitor (and a
        # login's session stays fresh instead of slowly expiring)
        if using_login:
            with SessionLocal() as db:
                profile = db.get(LoginProfile, spec.login_profile_id)
                if profile:
                    save_state(db, profile, new_state)
        else:
            _save_template_cookies(template_id, new_state)
        if attempt > 1:
            warnings = [f"Succeeded on attempt {attempt} after the site blocked or failed earlier ones"] + warnings
        return {"status": "done", "rows": rows, "warnings": warnings, "site": site, "attempts": attempt}


def _set_progress(run_id: int, text: str) -> None:
    with SessionLocal() as db:
        db.execute(update(Run).where(Run.id == run_id).values(progress=text[:300]))
        db.commit()


def _template_cookies(template_id: int) -> dict | None:
    with SessionLocal() as db:
        template = db.get(Template, template_id)
        if template and template.state_encrypted:
            try:
                return decrypt_json(template.state_encrypted)
            except ValueError:
                return None
    return None


def _save_template_cookies(template_id: int, state: dict | None) -> None:
    with SessionLocal() as db:
        template = db.get(Template, template_id)
        if template:
            template.state_encrypted = encrypt_json(state) if state else None
            db.commit()


def fail_interrupted_runs() -> None:
    """Runs that were in progress when the server stopped will never finish."""
    with SessionLocal() as db:
        db.execute(
            update(Run)
            .where(Run.status.in_(["pending", "running"]))
            .values(status="failed", error="Interrupted by a server restart", finished_at=utcnow())
        )
        db.commit()
