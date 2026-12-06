import asyncio
from contextlib import asynccontextmanager

from fastapi import FastAPI, HTTPException
from fastapi.security import HTTPAuthorizationCredentials
from fastapi.staticfiles import StaticFiles
from starlette.concurrency import run_in_threadpool
from starlette.middleware.base import BaseHTTPMiddleware
from starlette.responses import JSONResponse

from .auth import get_current_user, init_superadmin
from .browser import browser
from .config import API_KEY, FRONTEND_DIST
from .db import SessionLocal, init_db
from .livebrowser import live_sessions
from .routers import admin, auth, logins, preview, proxies, runs, templates
from .runner import fail_interrupted_runs
from .scheduler import run_scheduler_forever
from .snapshot import cleanup_snapshots_forever


def _session_role(token: str) -> str:
    with SessionLocal() as db:
        credentials = HTTPAuthorizationCredentials(scheme="Bearer", credentials=token)
        return get_current_user(credentials, db).role


class ApiKeyMiddleware(BaseHTTPMiddleware):
    async def dispatch(self, request, call_next):
        path = request.url.path.rstrip("/")
        method = request.method
        if not path.startswith("/api/"):
            return await call_next(request)
        # The preview iframe uses the generated snapshot address.
        if ((method == "GET" and (path == "/api/health" or path.startswith("/api/preview/")))
                or (method == "POST" and path == "/api/auth/login")):
            return await call_next(request)
        auth_header = request.headers.get("Authorization", "")
        token = (auth_header.removeprefix("Bearer ").strip() if auth_header.startswith("Bearer ")
                 else request.headers.get("X-API-Key", ""))
        if API_KEY and token == API_KEY:
            return await call_next(request)
        if not token:
            return JSONResponse(status_code=401, content={"detail": "Authentication required. Please log in."})
        try:
            role = await run_in_threadpool(_session_role, token)
        except HTTPException as exc:
            return JSONResponse(status_code=exc.status_code, content={"detail": exc.detail})

        if role == "viewer":
            can_read = method in ("GET", "HEAD") and (
                path in ("/api/templates", "/api/runs", "/api/auth/me")
                or path.startswith(("/api/templates/", "/api/runs/"))
            )
            can_change_password = method == "POST" and path == "/api/auth/change-password"
            if not can_read and not can_change_password:
                return JSONResponse(status_code=403, content={"detail": "Viewer accounts have read-only access."})
        return await call_next(request)


@asynccontextmanager
async def lifespan(app: FastAPI):
    init_db()
    init_superadmin()
    fail_interrupted_runs()
    await browser.start()
    reaper = asyncio.create_task(live_sessions.reap_forever())
    cleaner = asyncio.create_task(cleanup_snapshots_forever())
    scheduler = asyncio.create_task(run_scheduler_forever())
    yield
    reaper.cancel()
    cleaner.cancel()
    scheduler.cancel()
    await live_sessions.close_all()
    await browser.stop()


app = FastAPI(title="Zenscrape", version="3.0.0", lifespan=lifespan)
app.add_middleware(ApiKeyMiddleware)

app.include_router(auth.router)
app.include_router(admin.router)
app.include_router(preview.router)
app.include_router(templates.router)
app.include_router(runs.router)
app.include_router(logins.router)
app.include_router(proxies.router)


@app.get("/api/health")
def health():
    return {"status": "ok"}


# In production the built control panel is served from the same server.
if FRONTEND_DIST.is_dir():
    app.mount("/", StaticFiles(directory=FRONTEND_DIST, html=True), name="panel")
