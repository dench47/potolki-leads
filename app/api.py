from __future__ import annotations

import logging
import time
from collections import defaultdict, deque

from fastapi import FastAPI, Request
from fastapi.responses import HTMLResponse, JSONResponse
from pydantic import BaseModel

from app.config import BASE_DIR, Settings
from app.services.engine import DialogueEngine, LeadValidationError
from app.store import LeadStore

logger = logging.getLogger(__name__)

WEB_INDEX_PATH = BASE_DIR / "web" / "index.html"


class LeadIn(BaseModel):
    name: str = ""
    phone: str = ""
    object_type: str = ""
    area_m2: float | str | None = None
    deadline: str = ""
    event_id: str = ""
    website: str = ""  # honeypot, must stay empty


def create_api_app(engine: DialogueEngine, store: LeadStore, settings: Settings) -> FastAPI:
    app = FastAPI(title="Potolki Leads", docs_url=None, redoc_url=None, openapi_url=None)
    rate_buckets: dict[str, deque[float]] = defaultdict(deque)
    rate_window_sec = 600.0
    rate_limit = 30

    @app.get("/", response_class=HTMLResponse)
    async def index() -> HTMLResponse:
        try:
            html = WEB_INDEX_PATH.read_text(encoding="utf-8")
        except OSError:
            html = "<h1>Студия натяжных потолков</h1><p>Форма временно недоступна.</p>"
        return HTMLResponse(html)

    @app.get("/healthz")
    async def healthz() -> JSONResponse:
        try:
            db_ok = store.ping()
        except Exception:  # noqa: BLE001
            db_ok = False
        payload = {"status": "ok" if db_ok else "degraded", "db": db_ok, "time": int(time.time())}
        return JSONResponse(payload, status_code=200 if db_ok else 503)

    @app.post("/api/leads")
    async def create_lead(payload: LeadIn, request: Request) -> JSONResponse:
        if payload.website.strip():
            return JSONResponse({"ok": True})
        client_ip = (request.client.host if request.client else "unknown") or "unknown"
        forwarded = request.headers.get("x-forwarded-for", "")
        if forwarded:
            client_ip = forwarded.split(",")[0].strip() or client_ip
        bucket = rate_buckets[client_ip]
        now = time.monotonic()
        while bucket and now - bucket[0] > rate_window_sec:
            bucket.popleft()
        if len(bucket) >= rate_limit:
            return JSONResponse(
                {"ok": False, "error": "Слишком много заявок. Попробуйте позже."}, status_code=429
            )
        bucket.append(now)
        try:
            lead = await engine.create_site_lead(
                name=payload.name,
                phone=payload.phone,
                object_type=payload.object_type,
                area_m2=payload.area_m2,
                deadline=payload.deadline,
                event_id=payload.event_id,
            )
        except LeadValidationError as exc:
            return JSONResponse({"ok": False, "error": str(exc)}, status_code=422)
        except Exception as exc:  # noqa: BLE001
            logger.error("Site lead creation error: %s", type(exc).__name__)
            return JSONResponse(
                {"ok": False, "error": "Не удалось принять заявку. Попробуйте ещё раз."},
                status_code=500,
            )
        return JSONResponse({"ok": True, "id": lead.id})

    return app
