import asyncio

from fastapi import APIRouter, Body, Depends, HTTPException, WebSocket, WebSocketDisconnect
from sqlalchemy import select, update
from sqlalchemy.orm import Session

from ..crypto import decrypt_json
from ..db import get_db
from ..livebrowser import live_sessions
from ..models import LoginProfile, Template
from ..profiles import get_profile, import_cookies, save_state
from ..proxies import get_proxy, resolve
from ..schemas import LiveSessionOut, LoginProfileIn, LoginProfileOut

router = APIRouter(tags=["logins"])


@router.get("/api/login-profiles", response_model=list[LoginProfileOut])
def list_profiles(db: Session = Depends(get_db)):
    return db.scalars(select(LoginProfile).order_by(LoginProfile.name)).all()


@router.post("/api/login-profiles", response_model=LoginProfileOut, status_code=201)
def create_profile(body: LoginProfileIn, db: Session = Depends(get_db)):
    if body.proxy_id is not None:
        get_proxy(db, body.proxy_id)
    profile = LoginProfile(name=body.name, start_url=body.start_url, proxy_id=body.proxy_id)
    db.add(profile)
    db.commit()
    return profile


@router.put("/api/login-profiles/{profile_id}", response_model=LoginProfileOut)
def update_profile(profile_id: int, body: LoginProfileIn, db: Session = Depends(get_db)):
    profile = get_profile(db, profile_id)
    if body.proxy_id is not None:
        get_proxy(db, body.proxy_id)
    profile.name = body.name
    profile.start_url = body.start_url
    profile.proxy_id = body.proxy_id
    db.commit()
    return profile


@router.delete("/api/login-profiles/{profile_id}", status_code=204)
def delete_profile(profile_id: int, db: Session = Depends(get_db)):
    profile = get_profile(db, profile_id)
    db.execute(update(Template).where(Template.login_profile_id == profile_id).values(login_profile_id=None))
    db.delete(profile)
    db.commit()


@router.post("/api/login-profiles/{profile_id}/cookies", response_model=LoginProfileOut)
def add_cookies(profile_id: int, cookies: list[dict] = Body(...), db: Session = Depends(get_db)):
    """Import cookies exported from the user's own browser (JSON array)."""
    if not cookies:
        raise HTTPException(422, "No cookies given")
    import_cookies(db, get_profile(db, profile_id), cookies)
    return get_profile(db, profile_id)


@router.post("/api/login-profiles/{profile_id}/session", response_model=LiveSessionOut)
async def start_session(profile_id: int, db: Session = Depends(get_db)):
    """Open a live browser on the profile's start page (keeping any earlier login)."""
    profile = get_profile(db, profile_id)
    state = decrypt_json(profile.state_encrypted) if profile.state_encrypted else None
    try:
        session = await live_sessions.create(profile.id, profile.start_url, state, resolve(db, None, profile.id))
    except RuntimeError as exc:
        raise HTTPException(429, str(exc))
    return LiveSessionOut(id=session.id, profile_id=profile.id)


@router.post("/api/login-sessions/{session_id}/save", response_model=LoginProfileOut)
async def save_session(session_id: str, db: Session = Depends(get_db)):
    """Store the session's cookies in its profile and close the live browser."""
    session = live_sessions.get(session_id)
    if not session:
        raise HTTPException(404, "Login browser not found; it may have closed after being idle")
    profile = get_profile(db, session.profile_id)
    save_state(db, profile, await session.storage_state())
    await live_sessions.close(session_id)
    return profile


@router.delete("/api/login-sessions/{session_id}", status_code=204)
async def close_session(session_id: str):
    await live_sessions.close(session_id)


@router.websocket("/api/login-sessions/{session_id}/ws")
async def session_socket(websocket: WebSocket, session_id: str):
    session = live_sessions.get(session_id)
    if not session:
        await websocket.close(code=4404)
        return
    await websocket.accept()

    async def send_output():
        while not session.closed:
            events, frame = await session.next_output()
            for event in events:
                await websocket.send_json(event)
            if frame:
                await websocket.send_bytes(frame)

    sender = asyncio.create_task(send_output())
    try:
        while True:
            await session.handle(await websocket.receive_json())
    except WebSocketDisconnect:
        pass
    finally:
        sender.cancel()
