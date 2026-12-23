from contextlib import asynccontextmanager
import logging
import os
import secrets
from typing import Any

from fastapi import Depends, FastAPI, HTTPException, Request, Response, status
from fastapi.exceptions import RequestValidationError
from fastapi.responses import HTMLResponse, JSONResponse
from fastapi.security import HTTPBasic, HTTPBasicCredentials
from pydantic import BaseModel, Field

from app.api_common import api_response, require_munimai_api_key
from app.api_routes import router as api_router
from app.config import Settings, get_settings
from app.dashboard import build_dashboard_snapshot, render_dashboard_html
from app.db import create_mongo_client, ensure_indexes
from app.events import MongoRawEventStore, RawEventStoreProtocol
from app.followups import DemoClock, FollowupScheduler
from app.kipps_client import KippsClient
from app.lost_demand import LostDemandService
from app.orders import OrderService
from app.security import SlidingWindowRateLimiter
from app.webhook_auth import WebhookVerificationError, verify_webhook_signature

_basic_auth = HTTPBasic(auto_error=False)
logger = logging.getLogger("munimai.api.validation")
MAX_WEBHOOK_BODY_BYTES = 1_048_576  # 1 MiB


def _disabled_outbound_sender(*_args: Any, **_kwargs: Any) -> None:
    """Guarantees backend endpoints never send outbound WhatsApp messages."""
    raise RuntimeError("Outbound WhatsApp sending is disabled.")


class DemoClockAdvanceRequest(BaseModel):
    hours: int = Field(default=0, ge=0, le=720)
    minutes: int = Field(default=0, ge=0, le=43200)
    seconds: int = Field(default=0, ge=0, le=86400)


def create_app(
    *,
    settings: Settings | None = None,
    event_store: RawEventStoreProtocol | None = None,
    ping_fn: Any = None,
    demo_clock: DemoClock | None = None,
    enable_demo_clock: bool | None = None,
    dashboard_db: Any = None,
    order_service: OrderService | None = None,
    lost_demand_service: LostDemandService | None = None,
    followup_scheduler: FollowupScheduler | None = None,
    kipps_client: Any = None,
    api_rate_limit: int = 60,
    webhook_rate_limit: int = 60,
    dashboard_rate_limit: int = 20,
    max_webhook_body_bytes: int = MAX_WEBHOOK_BODY_BYTES,
) -> FastAPI:
    cfg = settings or get_settings()
    demo_enabled = (
        enable_demo_clock
        if enable_demo_clock is not None
        else os.getenv("DEMO_CLOCK_ENABLED", "false").strip().lower() in {"1", "true", "yes", "on"}
    )
    clock = demo_clock or DemoClock()

    @asynccontextmanager
    async def lifespan(app: FastAPI):
        if not (cfg.munimai_api_key or "").strip():
            raise RuntimeError(
                "Startup failed: MUNIMAI_API_KEY is missing. Set MUNIMAI_API_KEY in your environment or .env file."
            )

        mongo_client = None
        created_kipps_client = None
        app.state.db = dashboard_db

        if event_store is not None:
            app.state.event_store = event_store
            app.state.mongo_ping = ping_fn or (lambda: True)
        elif cfg.mongodb_uri:
            mongo_client = create_mongo_client(cfg.mongodb_uri)
            db = mongo_client[cfg.mongodb_db_name]
            ensure_indexes(db)
            if app.state.db is None:
                app.state.db = db
            app.state.event_store = MongoRawEventStore(db["raw_events"])
            app.state.mongo_ping = lambda: bool(
                mongo_client.admin.command("ping").get("ok") == 1
            )
        else:
            app.state.event_store = None
            app.state.mongo_ping = lambda: False

        # Instantiate services once per app lifecycle.
        if order_service is not None:
            app.state.order_service = order_service
        elif mongo_client is not None:
            app.state.order_service = OrderService(
                client=mongo_client,
                db_name=cfg.mongodb_db_name,
                store_id=cfg.store_id,
                stage_sync=None,  # post-commit CRM sync handled safely per request
                clock=clock,
            )
        else:
            app.state.order_service = None

        if lost_demand_service is not None:
            app.state.lost_demand_service = lost_demand_service
        elif mongo_client is not None:
            app.state.lost_demand_service = LostDemandService(
                client=mongo_client,
                db_name=cfg.mongodb_db_name,
                store_id=cfg.store_id,
                clock=clock,
            )
        else:
            app.state.lost_demand_service = None

        if followup_scheduler is not None:
            app.state.followup_scheduler = followup_scheduler
        elif mongo_client is not None:
            # Outbound WhatsApp sending stays disabled until separately verified.
            app.state.followup_scheduler = FollowupScheduler(
                client=mongo_client,
                db_name=cfg.mongodb_db_name,
                store_id=cfg.store_id,
                sender=_disabled_outbound_sender,
                approved_templates={},
                clock=clock,
            )
        else:
            app.state.followup_scheduler = None

        if kipps_client is not None:
            app.state.kipps_client = kipps_client
        elif cfg.kipps_api_key:
            created_kipps_client = KippsClient(
                base_url=cfg.kipps_api_base_url,
                api_key=cfg.kipps_api_key,
                auth_scheme=cfg.kipps_auth_scheme,
            )
            app.state.kipps_client = created_kipps_client
        else:
            app.state.kipps_client = None

        app.state.settings = cfg
        app.state.demo_clock = clock
        app.state.demo_clock_enabled = demo_enabled
        app.state.api_limiter = SlidingWindowRateLimiter(
            max_requests=api_rate_limit, window_seconds=60.0
        )
        app.state.webhook_limiter = SlidingWindowRateLimiter(
            max_requests=webhook_rate_limit, window_seconds=60.0
        )
        app.state.dashboard_limiter = SlidingWindowRateLimiter(
            max_requests=dashboard_rate_limit, window_seconds=60.0
        )
        app.state.max_webhook_body_bytes = max_webhook_body_bytes
        try:
            yield
        finally:
            if created_kipps_client is not None:
                created_kipps_client.close()
            if mongo_client is not None:
                mongo_client.close()

    app = FastAPI(
        title="MunimAI API",
        version="0.2.0",
        description=(
            "FastAPI integration layer exposing MunimAI business truth as JSON "
            "API Functions for Kipps.AI WhatsApp Agent. Free-form outbound WhatsApp "
            "replies and webhook signature verification remain UNRESOLVED."
        ),
        lifespan=lifespan,
    )

    @app.exception_handler(HTTPException)
    async def http_exception_handler(request: Request, exc: HTTPException) -> JSONResponse:
        # Return flat JSON bodies directly when our auth/API handlers provide a dict.
        if isinstance(exc.detail, dict):
            return JSONResponse(
                status_code=exc.status_code,
                content=exc.detail,
                headers=exc.headers,
            )
        return JSONResponse(
            status_code=exc.status_code,
            content={"detail": exc.detail},
            headers=exc.headers,
        )

    @app.exception_handler(RequestValidationError)
    async def validation_exception_handler(
        request: Request, exc: RequestValidationError
    ) -> JSONResponse:
        # Deliberately excludes submitted values ("input") so phone numbers/secrets never log.
        safe_errors = [
            {
                "location": error.get("loc"),
                "message": error.get("msg"),
                "type": error.get("type"),
            }
            for error in exc.errors()
        ]
        logger.warning(
            "API validation failed: path=%s errors=%s",
            request.url.path,
            safe_errors,
        )
        if request.url.path.startswith("/api/"):
            fields = [
                ".".join(str(part) for part in err.get("loc", ()))
                for err in exc.errors()
            ]
            msg = f"Invalid request input for field(s): {', '.join(fields) or 'body'}."
            return JSONResponse(
                status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
                content=api_response(
                    ok=False,
                    status_code="validation_error",
                    data={"invalid_fields": fields},
                    message_for_customer="Kripya sahi details (valid phone number, item aur quantity) bhejein.",
                    next_action="ask_clarifying_question",
                    error={"code": "validation_error", "message": msg},
                ),
            )
        return JSONResponse(
            status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
            content={"detail": safe_errors},
        )

    @app.exception_handler(Exception)
    async def unhandled_exception_handler(request: Request, _exc: Exception) -> JSONResponse:
        # Never leak stack traces, Mongo URIs, or secrets in HTTP 500 responses.
        if request.url.path.startswith("/api/"):
            return JSONResponse(
                status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
                content=api_response(
                    ok=False,
                    status_code="internal_error",
                    data={},
                    message_for_customer="Abhi technical dikkat aa gayi hai. Kripya thodi der baad try karein.",
                    next_action="retry_later",
                    error={"code": "internal_error", "message": "Internal server error."},
                ),
            )
        return JSONResponse(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            content={"detail": "Internal server error."},
        )

    def _check_rate_limit(request: Request, limiter: SlidingWindowRateLimiter) -> None:
        client_ip = request.client.host if request.client else "unknown"
        allowed, retry_after = limiter.allow(client_ip)
        if not allowed:
            raise HTTPException(
                status_code=status.HTTP_429_TOO_MANY_REQUESTS,
                detail="Rate limit exceeded. Try again later.",
                headers={"Retry-After": str(retry_after)},
            )

    app.include_router(api_router)

    @app.get("/health")
    def health(request: Request) -> dict[str, Any]:
        mongo_ok = False
        try:
            mongo_ok = bool(request.app.state.mongo_ping())
        except Exception:
            mongo_ok = False
        return {
            "status": "ok" if mongo_ok else "degraded",
            "mongo_connected": mongo_ok,
            "store_id": request.app.state.settings.store_id,
            "sniffer_enabled": request.app.state.settings.sniffer_enabled,
            "webhook_verify_signature": request.app.state.settings.webhook_verify_signature,
            "free_form_reply_status": "unresolved",
        }

    @app.post("/webhooks/sniffer")
    async def webhook_sniffer(request: Request, response: Response) -> dict[str, Any]:
        """TEMPORARY DISCOVERY ENDPOINT — disabled unless SNIFFER_ENABLED=true.

        When enabled, requires `X-MunimAI-Api-Key`. Stores headers and raw body
        in MongoDB with unique deduplication on (store_id, event_id).
        """
        active_cfg: Settings = request.app.state.settings
        if not active_cfg.sniffer_enabled:
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND,
                detail="Webhook sniffer is disabled. Set SNIFFER_ENABLED=true to enable temporarily.",
            )

        require_munimai_api_key(request)
        _check_rate_limit(request, request.app.state.webhook_limiter)
        response.headers["X-Security-Warning"] = "temporary-sniffer-endpoint"

        store: RawEventStoreProtocol | None = request.app.state.event_store
        if store is None:
            raise HTTPException(
                status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
                detail="MongoDB raw event store is not configured.",
            )

        raw_body = await request.body()
        if len(raw_body) > request.app.state.max_webhook_body_bytes:
            raise HTTPException(
                status_code=status.HTTP_413_CONTENT_TOO_LARGE,
                detail="Payload exceeds maximum allowed size.",
            )
        headers = dict(request.headers.items())

        try:
            verified = verify_webhook_signature(
                enabled=active_cfg.webhook_verify_signature,
                header_name=active_cfg.webhook_signature_header,
                secret=active_cfg.webhook_secret,
                headers=headers,
                raw_body=raw_body,
            )
        except WebhookVerificationError as exc:
            raise HTTPException(
                status_code=status.HTTP_401_UNAUTHORIZED,
                detail=str(exc),
            ) from exc

        result = store.save_event(
            store_id=active_cfg.store_id,
            endpoint=str(request.url.path),
            method=request.method,
            query_params=dict(request.query_params.items()),
            headers=headers,
            raw_body=raw_body,
            signature_verified=verified,
        )
        return {
            "ok": True,
            "warning": (
                "Temporary sniffer endpoint. Webhook signature verification is "
                f"{'ON' if active_cfg.webhook_verify_signature else 'OFF (OPEN RISK)'}."
            ),
            "free_form_reply_status": "unresolved",
            **result,
        }

    def _require_demo_clock(request: Request) -> DemoClock:
        if not request.app.state.demo_clock_enabled:
            raise HTTPException(
                status_code=status.HTTP_403_FORBIDDEN,
                detail="Demo test clock is disabled. Set DEMO_CLOCK_ENABLED=true for demos only.",
            )
        return request.app.state.demo_clock

    @app.get("/demo/clock")
    def get_demo_clock(request: Request) -> dict[str, Any]:
        """DEMO ONLY — returns the current test clock time."""
        c = _require_demo_clock(request)
        return {
            "demo_only": True,
            "now": c().isoformat(),
            "offset_seconds": c.offset_seconds(),
        }

    @app.post("/demo/clock/advance")
    def advance_demo_clock(request: Request, body: DemoClockAdvanceRequest) -> dict[str, Any]:
        """DEMO ONLY — advance the in-process test clock (never modifies OS time)."""
        c = _require_demo_clock(request)
        new_now = c.advance(hours=body.hours, minutes=body.minutes, seconds=body.seconds)
        return {
            "demo_only": True,
            "now": new_now.isoformat(),
            "offset_seconds": c.offset_seconds(),
        }

    @app.post("/demo/clock/reset")
    def reset_demo_clock(request: Request) -> dict[str, Any]:
        """DEMO ONLY — reset the test clock back to real UTC."""
        c = _require_demo_clock(request)
        return {
            "demo_only": True,
            "now": c.reset().isoformat(),
            "offset_seconds": c.offset_seconds(),
        }

    def _require_dashboard_auth(
        request: Request,
        credentials: HTTPBasicCredentials | None = Depends(_basic_auth),
    ) -> str:
        _check_rate_limit(request, request.app.state.dashboard_limiter)
        active_cfg: Settings = request.app.state.settings
        if not active_cfg.dashboard_password:
            raise HTTPException(
                status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
                detail="Dashboard is disabled: DASHBOARD_PASSWORD is not configured.",
            )
        if credentials is None:
            raise HTTPException(
                status_code=status.HTTP_401_UNAUTHORIZED,
                detail="Authentication required.",
                headers={"WWW-Authenticate": 'Basic realm="MunimAI Dashboard"'},
            )
        user_ok = secrets.compare_digest(credentials.username, active_cfg.dashboard_username)
        pass_ok = secrets.compare_digest(credentials.password, active_cfg.dashboard_password)
        if not (user_ok and pass_ok):
            raise HTTPException(
                status_code=status.HTTP_401_UNAUTHORIZED,
                detail="Invalid dashboard credentials.",
                headers={"WWW-Authenticate": 'Basic realm="MunimAI Dashboard"'},
            )
        return credentials.username

    @app.get("/dashboard/api/data")
    def dashboard_data(
        request: Request,
        _user: str = Depends(_require_dashboard_auth),
    ) -> dict[str, Any]:
        db = request.app.state.db
        if db is None:
            raise HTTPException(
                status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
                detail="MongoDB database is not configured.",
            )
        return build_dashboard_snapshot(db, store_id=request.app.state.settings.store_id)

    @app.get("/dashboard", response_class=HTMLResponse)
    def dashboard_html(
        request: Request,
        _user: str = Depends(_require_dashboard_auth),
    ) -> HTMLResponse:
        db = request.app.state.db
        if db is None:
            raise HTTPException(
                status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
                detail="MongoDB database is not configured.",
            )
        snap = build_dashboard_snapshot(db, store_id=request.app.state.settings.store_id)
        return HTMLResponse(content=render_dashboard_html(snap))

    return app


app = create_app()
