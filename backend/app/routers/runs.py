import csv
import io
import json
from typing import Literal

from fastapi import APIRouter, Depends, HTTPException
from fastapi.responses import Response
from sqlalchemy import select
from sqlalchemy.orm import Session

from ..db import get_db
from ..models import Run
from ..schemas import RunDetail, RunOut

router = APIRouter(prefix="/api/runs", tags=["runs"])


def _get(db: Session, run_id: int) -> Run:
    run = db.get(Run, run_id)
    if not run:
        raise HTTPException(404, "Run not found")
    return run


@router.get("", response_model=list[RunOut])
def list_runs(db: Session = Depends(get_db)):
    return db.scalars(select(Run).order_by(Run.id.desc()).limit(100)).all()


@router.get("/{run_id}", response_model=RunDetail)
def get_run(run_id: int, db: Session = Depends(get_db)):
    return _get(db, run_id)


@router.delete("/{run_id}", status_code=204)
def delete_run(run_id: int, db: Session = Depends(get_db)):
    db.delete(_get(db, run_id))
    db.commit()


@router.get("/{run_id}/export")
def export_run(run_id: int, format: Literal["json", "csv"] = "json", db: Session = Depends(get_db)):
    run = _get(db, run_id)
    if run.status != "done":
        raise HTTPException(409, "Run has not finished successfully")
    filename = f"run-{run.id}.{format}"
    headers = {"Content-Disposition": f'attachment; filename="{filename}"'}
    if format == "json":
        body = json.dumps(run.rows, ensure_ascii=False, indent=2)
        return Response(body, media_type="application/json", headers=headers)
    return Response(_to_csv(run), media_type="text/csv; charset=utf-8", headers=headers)


def _to_csv(run: Run) -> str:
    columns = [f["name"] for f in run.spec.get("fields", [])]
    if run.spec.get("detail") and run.spec["detail"].get("fields"):
        for f in run.spec["detail"]["fields"]:
            if f["name"] not in columns:
                columns.append(f["name"])
    if (run.spec.get("detail") or {}).get("strategy") == "bank_notice":
        columns = list(dict.fromkeys(key for row in (run.rows or []) for key in row))
    out = io.StringIO()
    writer = csv.writer(out)
    writer.writerow(columns)
    for row in (run.rows or []):
        writer.writerow([_cell(row.get(c)) for c in columns])
    return out.getvalue()


def _cell(value) -> str:
    if value is None:
        return ""
    if isinstance(value, list):
        return " | ".join("" if v is None else str(v) for v in value)
    return str(value)
