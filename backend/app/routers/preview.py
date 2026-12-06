from fastapi import APIRouter, Depends, HTTPException
from fastapi.responses import HTMLResponse
from sqlalchemy.orm import Session

from .. import snapshot
from ..browser import ScrapeError
from ..db import get_db
from ..profiles import load_state
from ..proxies import resolve
from ..schemas import PreviewIn, PreviewOut

router = APIRouter(prefix="/api/preview", tags=["preview"])


@router.post("", response_model=PreviewOut)
async def create_preview(body: PreviewIn, db: Session = Depends(get_db)):
    state = load_state(db, body.login_profile_id)
    proxy = resolve(db, body.proxy_id, body.login_profile_id)
    try:
        snap = await snapshot.capture(body.url, state, proxy)
    except ScrapeError as exc:
        raise HTTPException(502, str(exc))
    return PreviewOut(id=snap.id, url=snap.url, title=snap.title, site=snap.site)


@router.get("/{snapshot_id}", response_class=HTMLResponse)
def get_preview(snapshot_id: str):
    rendered = snapshot.render(snapshot_id)
    if rendered is None:
        raise HTTPException(404, "Preview not found or expired; load the page again")
    html, nonce = rendered
    # Only our picker may run, even if sanitizing missed something.
    csp = f"script-src 'nonce-{nonce}'; object-src 'none'; form-action 'none'; base-uri *"
    # Images and styles in the copy load from the target site in the user's own
    # browser; don't tell the site they are being viewed from our panel.
    return HTMLResponse(html, headers={"Content-Security-Policy": csp, "Referrer-Policy": "no-referrer"})
