"""Application entry point: lifespan, routes, and the observability + chaos middleware."""

import asyncio
import logging
import time
import uuid
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager

from fastapi import FastAPI, Request, Response
from fastapi.responses import JSONResponse
from sqlalchemy.exc import OperationalError, SQLAlchemyError
from starlette.routing import Match

from app import db, models  # noqa: F401  (models registers the tables on Base.metadata)
from app.chaos import SIMULATED_APP_ERROR, SIMULATED_DB_ERROR
from app.chaos import state as chaos
from app.config import settings
from app.logging_config import configure_logging
from app.metrics import HTTP_REQUEST_DURATION, HTTP_REQUESTS
from app.routes import router

configure_logging(settings.service_name, settings.log_level)
logger = logging.getLogger("orders")

UNMATCHED = "unmatched"
_EXEMPT_PATHS = {"/health", "/ready", "/metrics"}


@asynccontextmanager
async def lifespan(app: FastAPI) -> AsyncIterator[None]:
    database = db.engine.url.render_as_string(hide_password=True)
    try:
        db.init_schema()
        logger.info("service started", extra={"database": database})
    except SQLAlchemyError as exc:
        # Start anyway: /health stays up, /ready reports 503 and retries the schema setup,
        # so the service recovers by itself once the database is back (no crash loop).
        logger.warning(
            "service started without database; will retry from /ready",
            extra={"database": database, "error": str(exc).splitlines()[0]},
        )
    yield
    logger.info("service stopping")


app = FastAPI(title="OpsPilot Orders Service", version="0.1.0", lifespan=lifespan)
app.include_router(router)


def is_chaos_exempt(path: str) -> bool:
    """Probes, metrics and the admin API must keep working while faults are active."""
    return path in _EXEMPT_PATHS or path == "/admin" or path.startswith("/admin/")


def route_template(request: Request) -> str:
    """The matched route's template (e.g. /products/{product_id}), keeping label cardinality low."""
    route = request.scope.get("route")
    if route is not None:
        return route.path
    # Not routed (chaos short-circuited the request, or no route matched): match by hand.
    partial = None
    for candidate in request.app.router.routes:
        match, _ = candidate.matches(request.scope)
        if match == Match.FULL:
            return candidate.path
        if match == Match.PARTIAL and partial is None:
            partial = candidate.path  # path matched, method did not (405)
    return partial or UNMATCHED


def database_unavailable(request_id: str, path: str, error: str) -> JSONResponse:
    """Shared by real database failures and the simulated outage, so both look identical."""
    logger.error("database error", extra={"request_id": request_id, "path": path, "error": error})
    return JSONResponse({"detail": "database unavailable"}, status_code=503)


@app.exception_handler(OperationalError)
async def handle_database_error(request: Request, exc: OperationalError) -> JSONResponse:
    request_id = getattr(request.state, "request_id", "")
    return database_unavailable(request_id, request.url.path, str(exc).splitlines()[0])


async def apply_chaos(request_id: str, path: str) -> tuple[Response | None, list[str]]:
    """Apply active faults. Returns a short-circuit response (or None) and the faults applied."""
    cfg = chaos.config
    applied: list[str] = []
    if cfg.latency_ms > 0:
        await asyncio.sleep(cfg.latency_ms / 1000)
        applied.append("latency")
    if cfg.leak_kb_per_request > 0:
        chaos.leak()
        applied.append("memory_leak")
    if cfg.db_down:
        applied.append("db_down")
        return database_unavailable(request_id, path, SIMULATED_DB_ERROR), applied
    if chaos.should_fail():
        applied.append("errors")
        logger.error(
            "unhandled error",
            extra={"request_id": request_id, "path": path, "error": SIMULATED_APP_ERROR},
        )
        return JSONResponse({"detail": "internal server error"}, status_code=500), applied
    return None, applied


@app.middleware("http")
async def observe_requests(request: Request, call_next) -> Response:
    incoming_id = request.headers.get("x-request-id", "")
    request_id = incoming_id if 0 < len(incoming_id) <= 128 else uuid.uuid4().hex
    request.state.request_id = request_id
    path = request.url.path
    start = time.perf_counter()

    faults: list[str] = []
    response: Response | None = None
    try:
        if not is_chaos_exempt(path):
            response, faults = await apply_chaos(request_id, path)
        if response is None:
            response = await call_next(request)
    except Exception:
        logger.exception("unhandled error", extra={"request_id": request_id, "path": path})
        response = JSONResponse({"detail": "internal server error"}, status_code=500)

    duration = time.perf_counter() - start
    template = route_template(request)
    HTTP_REQUESTS.labels(request.method, template, str(response.status_code)).inc()
    HTTP_REQUEST_DURATION.labels(request.method, template).observe(duration)
    response.headers["x-request-id"] = request_id

    fields = {
        "request_id": request_id,
        "method": request.method,
        "path": path,
        "route": template,
        "status": response.status_code,
        "duration_ms": round(duration * 1000, 2),
        "client": request.client.host if request.client else None,
    }
    if faults:
        fields["chaos"] = faults
    level = logging.ERROR if response.status_code >= 500 else logging.INFO
    logger.log(level, "request", extra=fields)
    return response
