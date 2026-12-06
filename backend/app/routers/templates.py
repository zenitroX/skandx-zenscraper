from fastapi import APIRouter, BackgroundTasks, Depends, Header, HTTPException
from sqlalchemy import select
from sqlalchemy.orm import Session

from .. import extractor
from ..browser import LoginExpired, ScrapeError
from ..db import get_db
from ..models import Run, Template
from ..profiles import get_profile, load_state, mark_expired
from ..proxies import get_proxy, resolve
from ..schemas import RunOut, TemplateIn, TemplateOut, TemplateSpec, TestResult
from ..runner import execute_run

router = APIRouter(prefix="/api/templates", tags=["templates"])

TEST_MAX_PAGES = 2
TEST_MAX_DETAILS = 3


def _get(db: Session, template_id: int) -> Template:
    template = db.get(Template, template_id)
    if not template:
        raise HTTPException(404, "Template not found")
    return template


def _apply(db: Session, template: Template, body: TemplateIn) -> None:
    if body.login_profile_id is not None:
        get_profile(db, body.login_profile_id)  # 404 if it doesn't exist
    if body.proxy_id is not None:
        get_proxy(db, body.proxy_id)
    if (body.url, body.proxy_id) != (template.url, template.proxy_id):
        template.state_encrypted = None  # kept cookies belong to the old site/IP
    template.name = body.name
    template.url = body.url
    template.list_selector = body.list_selector
    template.fields = [f.model_dump() for f in body.fields]
    template.login_profile_id = body.login_profile_id
    template.proxy_id = body.proxy_id
    template.pagination = body.pagination.model_dump()
    template.detail = body.detail.model_dump() if body.detail else None
    template.wait_for = body.wait_for
    template.webhook_url = body.webhook_url
    template.schedule = body.schedule
    template.schedule_enabled = body.schedule_enabled
    if body.schedule_enabled and body.schedule:
        from ..scheduler import compute_next_run
        template.next_run_at = compute_next_run(body.schedule)
    else:
        template.next_run_at = None


def _spec(template: Template) -> TemplateSpec:
    return TemplateSpec(
        url=template.url,
        list_selector=template.list_selector,
        fields=template.fields,
        login_profile_id=template.login_profile_id,
        proxy_id=template.proxy_id,
        pagination=template.pagination,
        detail=template.detail,
        wait_for=template.wait_for,
        webhook_url=template.webhook_url,
        schedule=template.schedule,
        schedule_enabled=bool(template.schedule_enabled),
    )


@router.get("", response_model=list[TemplateOut])
def list_templates(db: Session = Depends(get_db)):
    return db.scalars(select(Template).order_by(Template.updated_at.desc())).all()


@router.post("", response_model=TemplateOut, status_code=201)
def create_template(body: TemplateIn, db: Session = Depends(get_db)):
    template = Template()
    _apply(db, template, body)
    db.add(template)
    db.commit()
    return template


@router.post("/test", response_model=TestResult)
async def test_template(spec: TemplateSpec, db: Session = Depends(get_db)):
    """Run a template spec once without saving it (used by the editor's Test button).

    Scraping problems (blocked, login expired) come back as `error` together with
    the site analysis, so the panel can explain what happened.
    """
    state = load_state(db, spec.login_profile_id)
    proxy = resolve(db, spec.proxy_id, spec.login_profile_id)
    # Keep tests quick; a run collects everything
    limited = []
    if spec.pagination.type != "none" and spec.pagination.max_pages > TEST_MAX_PAGES:
        spec.pagination.max_pages = TEST_MAX_PAGES
        limited.append(f"{TEST_MAX_PAGES} pages")
    if spec.detail and spec.detail.max_items > TEST_MAX_DETAILS:
        spec.detail.max_items = TEST_MAX_DETAILS
        limited.append(f"{TEST_MAX_DETAILS} detail pages")
    try:
        rows, warnings, site, _ = await extractor.extract(spec, state, proxy, using_login=state is not None)
    except LoginExpired as exc:
        mark_expired(db, spec.login_profile_id)
        return TestResult(rows=[], warnings=[], site=exc.site, error=str(exc))
    except ScrapeError as exc:
        return TestResult(rows=[], warnings=[], site=exc.site, error=str(exc))
    if limited:
        warnings = [f"Test limited to {' and '.join(limited)}; a real run collects everything"] + [
            w for w in warnings if not w.startswith(("Stopped at the page limit", "Opened detail pages for the first"))
        ]
    return TestResult(rows=rows, warnings=warnings, site=site)


@router.get("/{template_id}", response_model=TemplateOut)
def get_template(template_id: int, db: Session = Depends(get_db)):
    return _get(db, template_id)


@router.put("/{template_id}", response_model=TemplateOut)
def update_template(template_id: int, body: TemplateIn, db: Session = Depends(get_db)):
    template = _get(db, template_id)
    _apply(db, template, body)
    db.commit()
    return template


@router.delete("/{template_id}", status_code=204)
def delete_template(template_id: int, db: Session = Depends(get_db)):
    db.delete(_get(db, template_id))
    db.commit()


@router.get("/{template_id}/runs", response_model=list[RunOut])
def list_runs(template_id: int, db: Session = Depends(get_db)):
    _get(db, template_id)
    return db.scalars(
        select(Run).where(Run.template_id == template_id).order_by(Run.id.desc()).limit(100)
    ).all()


def active_notice_run(db: Session, template: Template):
    if (template.detail or {}).get("strategy") != "bank_notice":
        return None
    return db.scalar(select(Run).where(
        Run.template_id == template.id, Run.status.in_(("pending", "running")),
    ).order_by(Run.id.desc()).limit(1))


@router.post("/{template_id}/runs", response_model=RunOut, status_code=202)
def start_run(template_id: int, tasks: BackgroundTasks, db: Session = Depends(get_db),
              x_zs_staff_queue: bool = Header(False)):
    template = db.get(Template, template_id, with_for_update=True)
    if template is None:
        raise HTTPException(404, "Template not found")
    spec = _spec(template)
    saved_spec = spec.model_dump()
    staff_queue = x_zs_staff_queue
    if active := active_notice_run(db, template):
        if bool(active.spec.get("notice_staff_queue")) != staff_queue:
            raise HTTPException(409, "A notice batch for this template is already running.")
        return active
    if staff_queue:
        saved_spec["notice_staff_queue"] = True
    run = Run(template_id=template.id, spec=saved_spec, warnings=[])
    db.add(run)
    db.commit()
    tasks.add_task(execute_run, run.id)
    return run
