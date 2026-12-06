"""SuperAdmin control panel: system performance, live scrape monitors, and user administration."""

import os
import shutil
import time
from typing import Annotated

from fastapi import APIRouter, Depends, HTTPException, status
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from ..auth import hash_password, require_admin, require_superadmin
from ..browser import MAX_BATCH_PAGES, MAX_INTERACTIVE_PAGES, browser
from ..db import get_db
from ..livebrowser import live_sessions
from ..models import Proxy, Run, Template, User, utcnow
from ..schemas import (
    AdminMetrics,
    BrowserMetrics,
    ProxyMetrics,
    ScraperMetrics,
    SystemMetrics,
    UserCreate,
    UserOut,
)
from ..snapshot import cleanup_snapshots

router = APIRouter(prefix="/api/admin", tags=["admin"])


def _read_meminfo() -> dict:
    """Read Linux /proc/meminfo or provide safe fallback."""
    mem: dict[str, int] = {}
    try:
        with open("/proc/meminfo", "r") as f:
            for line in f:
                parts = line.split(":")
                if len(parts) == 2:
                    key = parts[0].strip()
                    val = parts[1].strip().split()[0]
                    if val.isdigit():
                        mem[key] = int(val) // 1024  # convert kB to MB
    except Exception:
        pass
    return mem


def _read_uptime() -> int:
    try:
        with open("/proc/uptime", "r") as f:
            return int(float(f.readline().split()[0]))
    except Exception:
        return 0


@router.get("/metrics", response_model=AdminMetrics)
def get_admin_metrics(
    _: Annotated[User, Depends(require_admin)],
    db: Session = Depends(get_db),
):
    # --- System / Hardware ---
    try:
        load1, load5, load15 = os.getloadavg()
    except Exception:
        load1 = load5 = load15 = 0.0

    meminfo = _read_meminfo()
    total_mem = meminfo.get("MemTotal", 2048)
    free_mem = meminfo.get("MemAvailable", meminfo.get("MemFree", 1024))
    used_mem = max(0, total_mem - free_mem)
    mem_pct = round((used_mem / total_mem) * 100, 1) if total_mem > 0 else 0.0

    swap_total = meminfo.get("SwapTotal", 0)
    swap_free = meminfo.get("SwapFree", 0)
    swap_used = max(0, swap_total - swap_free)

    disk = shutil.disk_usage("/")
    disk_total_gb = round(disk.total / (1024**3), 2)
    disk_used_gb = round(disk.used / (1024**3), 2)
    disk_free_gb = round(disk.free / (1024**3), 2)
    disk_pct = round((disk.used / disk.total) * 100, 1) if disk.total > 0 else 0.0

    sys_metrics = SystemMetrics(
        cpu_load_1m=round(load1, 2),
        cpu_load_5m=round(load5, 2),
        cpu_load_15m=round(load15, 2),
        memory_total_mb=total_mem,
        memory_used_mb=used_mem,
        memory_free_mb=free_mem,
        memory_percent=mem_pct,
        swap_total_mb=swap_total,
        swap_used_mb=swap_used,
        disk_total_gb=disk_total_gb,
        disk_used_gb=disk_used_gb,
        disk_free_gb=disk_free_gb,
        disk_percent=disk_pct,
        uptime_seconds=_read_uptime(),
    )

    # --- Browser & Concurrency ---
    interactive_in_use = MAX_INTERACTIVE_PAGES - browser._interactive_slots._value
    batch_in_use = MAX_BATCH_PAGES - browser._batch_slots._value

    browser_metrics = BrowserMetrics(
        channel=browser.channel,
        version=browser._browser.version if browser._browser else None,
        user_agent=browser.user_agent,
        interactive_slots_total=MAX_INTERACTIVE_PAGES,
        interactive_slots_in_use=max(0, interactive_in_use),
        batch_slots_total=MAX_BATCH_PAGES,
        batch_slots_in_use=max(0, batch_in_use),
        active_live_sessions=len(live_sessions._sessions),
    )

    # --- Scraper Performance ---
    total_templates = db.scalar(select(func.count(Template.id))) or 0
    scheduled_templates = db.scalar(select(func.count(Template.id)).where(Template.schedule_enabled.is_(True))) or 0
    total_runs = db.scalar(select(func.count(Run.id))) or 0
    runs_done = db.scalar(select(func.count(Run.id)).where(Run.status == "done")) or 0
    runs_failed = db.scalar(select(func.count(Run.id)).where(Run.status == "failed")) or 0
    runs_running = db.scalar(select(func.count(Run.id)).where(Run.status == "running")) or 0

    finished_runs = runs_done + runs_failed
    success_rate = round((runs_done / finished_runs) * 100, 1) if finished_runs > 0 else 100.0

    # Calculate total extracted rows
    rows_query = db.scalars(select(Run.rows).where(Run.rows.isnot(None))).all()
    total_rows = sum(len(r) for r in rows_query if isinstance(r, list))

    scraper_metrics = ScraperMetrics(
        total_templates=total_templates,
        scheduled_templates=scheduled_templates,
        total_runs=total_runs,
        runs_done=runs_done,
        runs_failed=runs_failed,
        runs_running=runs_running,
        success_rate_percent=success_rate,
        total_rows_extracted=total_rows,
    )

    # --- Proxies ---
    all_proxies = db.scalars(select(Proxy)).all()
    total_proxies = len(all_proxies)
    healthy_proxies = sum(1 for p in all_proxies if p.last_check and p.last_check.get("ok") is True)
    failing_proxies = sum(1 for p in all_proxies if p.last_check and p.last_check.get("ok") is False)

    proxy_metrics = ProxyMetrics(
        total_proxies=total_proxies,
        healthy_proxies=healthy_proxies,
        failing_proxies=failing_proxies,
    )

    # --- Active Runs ---
    running_runs = db.scalars(select(Run).where(Run.status == "running").order_by(Run.created_at.desc())).all()
    active_runs_list = []
    for r in running_runs:
        active_runs_list.append({
            "id": r.id,
            "template_id": r.template_id,
            "template_name": r.template.name if r.template else "Deleted template",
            "progress": r.progress or "Running...",
            "attempts": r.attempts or 1,
            "created_at": r.created_at.isoformat() if r.created_at else None,
        })

    return AdminMetrics(
        system=sys_metrics,
        browser=browser_metrics,
        scraper=scraper_metrics,
        proxy=proxy_metrics,
        active_runs=active_runs_list,
    )


# --- User Management ---

@router.get("/users", response_model=list[UserOut])
def list_users(
    _: Annotated[User, Depends(require_admin)],
    db: Session = Depends(get_db),
):
    return db.scalars(select(User).order_by(User.id)).all()


@router.post("/users", response_model=UserOut, status_code=201)
def create_user(
    body: UserCreate,
    current_user: Annotated[User, Depends(require_admin)],
    db: Session = Depends(get_db),
):
    if current_user.role != "superadmin" and body.role == "superadmin":
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Only a SuperAdmin can create another SuperAdmin account",
        )

    existing = db.scalar(select(User).where((User.username == body.username) | (User.email == body.email)))
    if existing:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="A user with that username or email already exists",
        )

    user = User(
        username=body.username.strip(),
        email=body.email.strip(),
        password_hash=hash_password(body.password),
        role=body.role,
        is_active=True,
        created_at=utcnow(),
    )
    db.add(user)
    db.commit()
    db.refresh(user)
    return user


@router.delete("/users/{user_id}", status_code=204)
def delete_user(
    user_id: int,
    current_user: Annotated[User, Depends(require_admin)],
    db: Session = Depends(get_db),
):
    if user_id == current_user.id:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="You cannot delete your own active account",
        )

    user = db.get(User, user_id)
    if not user:
        raise HTTPException(status_code=404, detail="User not found")

    if current_user.role != "superadmin" and user.role == "superadmin":
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Admins cannot delete a SuperAdmin account",
        )

    # Prevent deleting the last superadmin
    if user.role == "superadmin":
        superadmin_count = db.scalar(select(func.count(User.id)).where(User.role == "superadmin"))
        if superadmin_count and superadmin_count <= 1:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail="Cannot delete the system's only SuperAdmin account",
            )

    db.delete(user)
    db.commit()


# --- Emergency Scraper Operations ---

@router.post("/runs/{run_id}/cancel", status_code=200)
def cancel_stuck_run(
    run_id: int,
    _: Annotated[User, Depends(require_admin)],
    db: Session = Depends(get_db),
):
    run = db.get(Run, run_id)
    if not run:
        raise HTTPException(status_code=404, detail="Run not found")
    if run.status not in ("running", "pending"):
        return {"status": run.status, "message": "Run is not active"}

    run.status = "failed"
    run.error = "Manually terminated by Admin"
    run.finished_at = utcnow()
    db.commit()
    return {"status": "failed", "message": f"Run #{run_id} successfully cancelled"}


@router.post("/cleanup-snapshots", status_code=200)
def trigger_snapshot_cleanup(_: Annotated[User, Depends(require_admin)]):
    removed = cleanup_snapshots()
    return {"ok": True, "removed_count": removed}
