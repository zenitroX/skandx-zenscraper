from fastapi import APIRouter, Depends
from sqlalchemy import select, update
from sqlalchemy.orm import Session

from .. import proxies
from ..crypto import encrypt_json
from ..db import get_db
from ..models import LoginProfile, Proxy, Template
from ..schemas import ProxyIn, ProxyOut

router = APIRouter(prefix="/api/proxies", tags=["proxies"])


def _apply(proxy: Proxy, body: ProxyIn) -> None:
    proxy.name = body.name
    proxy.server = body.server
    proxy.username = body.username
    proxy.timezone = body.timezone
    proxy.locale = body.locale
    if body.password is not None:
        proxy.password_encrypted = encrypt_json(body.password) if body.password else None
    proxy.last_check = None  # settings changed; the old check no longer applies


@router.get("", response_model=list[ProxyOut])
def list_proxies(db: Session = Depends(get_db)):
    return db.scalars(select(Proxy).order_by(Proxy.name)).all()


@router.post("", response_model=ProxyOut, status_code=201)
def create_proxy(body: ProxyIn, db: Session = Depends(get_db)):
    proxy = Proxy()
    _apply(proxy, body)
    db.add(proxy)
    db.commit()
    return proxy


@router.put("/{proxy_id}", response_model=ProxyOut)
def update_proxy(proxy_id: int, body: ProxyIn, db: Session = Depends(get_db)):
    proxy = proxies.get_proxy(db, proxy_id)
    _apply(proxy, body)
    db.commit()
    return proxy


@router.delete("/{proxy_id}", status_code=204)
def delete_proxy(proxy_id: int, db: Session = Depends(get_db)):
    proxy = proxies.get_proxy(db, proxy_id)
    for model in (Template, LoginProfile):
        db.execute(update(model).where(model.proxy_id == proxy_id).values(proxy_id=None))
    db.delete(proxy)
    db.commit()


@router.post("/{proxy_id}/check", response_model=ProxyOut)
async def check_proxy(proxy_id: int, db: Session = Depends(get_db)):
    """Connect through the proxy and record its public IP, location and owner."""
    proxy = proxies.get_proxy(db, proxy_id)
    result = await proxies.check(proxies.to_config(proxy))
    proxy.last_check = result
    # Match the browser's clock to the proxy's location unless the user chose one
    if result.get("timezone") and not proxy.timezone:
        proxy.timezone = result["timezone"]
    db.commit()
    return proxy
