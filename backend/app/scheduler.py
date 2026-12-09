"""Template execution scheduler.

Supports interval formats ('15m', '1h', '6h', '12h', '24h', '1d', '7d', 'daily', 'hourly')
and standard 5-part cron expressions ('0 8 * * *', '*/30 * * * *').
Periodically polls the database for due templates and executes runs.
"""

import asyncio
from datetime import UTC, datetime, timedelta
import logging
import re

from sqlalchemy import select

from .config import SCHEDULER_INTERVAL_SECONDS
from .db import SessionLocal
from .models import Run, Template, utcnow
from .runner import execute_run

log = logging.getLogger(__name__)

# Interval regex like "15m", "2h", "1d", "7d"
_INTERVAL_RE = re.compile(r"^(\d+)\s*([mhd])$", re.IGNORECASE)


def compute_next_run(schedule_str: str | None, from_time: datetime | None = None) -> datetime | None:
    """Computes the next datetime a schedule should trigger."""
    if not schedule_str:
        return None
    now = from_time or utcnow()
    schedule_str = schedule_str.strip().lower()

    # Predefined shortcuts
    if schedule_str == "hourly":
        return now + timedelta(hours=1)
    if schedule_str in ("daily", "every day"):
        return now + timedelta(days=1)
    if schedule_str in ("weekly", "every week"):
        return now + timedelta(days=7)

    # Simple intervals
    m = _INTERVAL_RE.match(schedule_str)
    if m:
        val = int(m.group(1))
        unit = m.group(2).lower()
        if unit == "m":
            return now + timedelta(minutes=max(1, val))
        if unit == "h":
            return now + timedelta(hours=max(1, val))
        if unit == "d":
            return now + timedelta(days=max(1, val))

    # Standard 5-part cron expression: minute hour day month day_of_week
    parts = schedule_str.split()
    if len(parts) == 5:
        return _next_cron_run(parts, now)

    return None


def _next_cron_run(parts: list[str], now: datetime) -> datetime | None:
    """Calculates next run for standard 5-part cron expression minute-by-minute."""
    # Look up to 14 days ahead for next matching minute
    candidate = now.replace(second=0, microsecond=0) + timedelta(minutes=1)
    limit = now + timedelta(days=14)

    def matches(val: int, expr: str) -> bool:
        if expr == "*":
            return True
        if expr.startswith("*/"):
            step = int(expr[2:])
            return val % step == 0
        if "," in expr:
            return any(matches(val, part) for part in expr.split(","))
        if "-" in expr:
            start, end = map(int, expr.split("-"))
            return start <= val <= end
        try:
            return val == int(expr)
        except ValueError:
            return False

    while candidate <= limit:
        # cron: minute (0-59), hour (0-23), day (1-31), month (1-12), day_of_week (0-6, 0=Sun or Mon)
        # Python weekday: Mon is 0, Sun is 6
        cron_dow = (candidate.weekday() + 1) % 7  # 0=Sun, 1=Mon, ..., 6=Sat
        if (
            matches(candidate.minute, parts[0])
            and matches(candidate.hour, parts[1])
            and matches(candidate.day, parts[2])
            and matches(candidate.month, parts[3])
            and matches(cron_dow, parts[4])
        ):
            return candidate
        candidate += timedelta(minutes=1)

    return None


async def run_scheduler_forever() -> None:
    """Background polling loop that checks for due scheduled templates."""
    log.info("Scheduler started with interval %ds", SCHEDULER_INTERVAL_SECONDS)
    while True:
        try:
            _check_and_trigger_due()
        except Exception:
            log.exception("Error checking scheduled templates")
        await asyncio.sleep(SCHEDULER_INTERVAL_SECONDS)


def _check_and_trigger_due() -> None:
    now = utcnow()
    with SessionLocal() as db:
        due_templates = db.scalars(
            select(Template).where(
                Template.schedule_enabled.is_(True),
                Template.next_run_at <= now,
            )
        ).all()

        for template in due_templates:
            log.info("Triggering scheduled run for template '%s' (ID %d)", template.name, template.id)
            # Create a run
            from .routers.templates import _spec, active_notice_run

            if (template.detail or {}).get("strategy") == "bank_notice":
                template = db.get(Template, template.id, with_for_update=True, populate_existing=True)
                if not template or not template.schedule_enabled or not template.next_run_at:
                    db.rollback()
                    continue
                next_run_at = template.next_run_at
                if next_run_at.tzinfo is None:
                    next_run_at = next_run_at.replace(tzinfo=UTC)
                if next_run_at > now:
                    db.rollback()
                    continue
                if active_notice_run(db, template):
                    template.next_run_at = compute_next_run(template.schedule, from_time=now)
                    db.commit()
                    continue

            run = Run(
                template_id=template.id,
                spec=_spec(template).model_dump(),
                warnings=[],
            )
            db.add(run)
            db.flush()  # assign run.id

            # Calculate and set the next run
            template.next_run_at = compute_next_run(template.schedule, from_time=now)
            db.commit()

            # Launch execution task
            asyncio.create_task(execute_run(run.id))
