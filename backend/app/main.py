"""FastAPI application factory."""

from __future__ import annotations

import re
import time
import uuid
from collections.abc import AsyncIterator, Awaitable, Callable
from contextlib import asynccontextmanager
from pathlib import Path

import httpx
import psycopg
from fastapi import FastAPI, Request, Response
from fastapi.exceptions import RequestValidationError
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse, JSONResponse
from pydantic import BaseModel
from sqlalchemy.exc import DataError

from app.ai.embeddings import MiniLM
from app.ai.gateway import Gateway
from app.ai.question_filter import QuestionFilter
from app.ai.tracing import make_provider
from app.api import ai as ai_api
from app.api import auth as auth_api
from app.api import documents as documents_api
from app.api import lookups as lookups_api
from app.api import money as money_api
from app.api import quickbooks as quickbooks_api
from app.api import users as users_api
from app.auth.throttle import Throttle
from app.companies import CompanyDatabases, Directory
from app.core.config import Environment, Settings, get_settings
from app.core.logs import get_logger, request_id_var, setup_logging, tenant_var, user_var
from app.core.security_headers import SecurityHeadersMiddleware
from app.db.session import make_engine
from app.security import (
    build_audit_signer,
    build_cipher,
    build_log_redactor,
    build_realm_index,
)
from app.tenancy import UnknownHostError, parse_host

# Load balancers and uptime checks call these by IP address, so they skip the host check.
HOST_CHECK_EXEMPT = frozenset({"/api/health"})
# Intuit only sends sandbox sign-ins back to http://localhost, so in development that address
# stays valid for the QuickBooks callback even when the app is served on another name (a
# phone on the same Wi-Fi, docs/phone-testing.md). The callback forwards to the company site.
DEV_LOCALHOST_PATHS = frozenset({"/api/integrations/quickbooks/callback"})
REQUEST_ID_RE = re.compile(r"^[A-Za-z0-9-]{8,64}$")
log = get_logger("parttrail.http")


class HealthResponse(BaseModel):
    status: str


class VersionResponse(BaseModel):
    name: str
    version: str
    environment: str


def create_app(settings: Settings | None = None) -> FastAPI:
    settings = settings or get_settings()
    setup_logging(settings.log_level, build_log_redactor(settings))
    # API docs are useful in development but leak the API surface in production.
    docs = not settings.is_production

    @asynccontextmanager
    async def lifespan(application: FastAPI) -> AsyncIterator[None]:
        yield
        application.state.http.close()
        application.state.ai_http.close()
        if application.state.tracer_provider is not None:
            application.state.tracer_provider.shutdown()
        application.state.databases.dispose_all()
        application.state.platform_engine.dispose()

    app = FastAPI(
        lifespan=lifespan,
        title=settings.app_name,
        version=settings.version,
        docs_url="/api/docs" if docs else None,
        redoc_url=None,
        openapi_url="/api/openapi.json" if docs else None,
    )
    app.state.settings = settings
    # The company directory; each company's own database is reached through `databases`.
    app.state.platform_engine = make_engine(settings)  # connects lazily, on first use
    app.state.directory = Directory(app.state.platform_engine)
    app.state.databases = CompanyDatabases(settings)
    app.state.cipher = build_cipher(settings)
    app.state.realm_index = build_realm_index(settings)
    app.state.audit_signer = build_audit_signer(settings)
    app.state.sign_in_throttle = Throttle(settings.sign_in_failures_per_address)
    app.state.http = httpx.Client(follow_redirects=False)  # for Intuit; swapped out in tests
    # Model providers get their own client: separate connection pool and timeouts.
    app.state.ai_http = httpx.Client(follow_redirects=False)
    app.state.tracer_provider = make_provider(settings.phoenix_endpoint)
    app.state.question_filter = (
        QuestionFilter(app.state.platform_engine, MiniLM(Path(settings.embedding_model_dir)))
        if settings.embedding_model_dir
        else None
    )
    app.state.ai = Gateway(
        app.state.cipher,
        settings,
        app.state.ai_http,
        build_log_redactor(settings),
        app.state.tracer_provider.get_tracer("parttrail.ai") if app.state.tracer_provider else None,
    )

    @app.middleware("http")
    async def only_our_hosts(
        request: Request, call_next: Callable[[Request], Awaitable[Response]]
    ) -> Response:
        if request.url.path not in HOST_CHECK_EXEMPT:
            try:
                parse_host(request.headers.get("host", ""), settings.base_domain)
            except UnknownHostError:
                if not _dev_localhost(request):
                    return JSONResponse({"detail": "Unknown host."}, status_code=400)
        return await call_next(request)

    def _dev_localhost(request: Request) -> bool:
        hostname = request.headers.get("host", "").split(":", 1)[0].lower()
        return (
            settings.environment is Environment.DEVELOPMENT
            and hostname == "localhost"
            and request.url.path in DEV_LOCALHOST_PATHS
        )

    async def unusable_data(request: Request, exc: Exception) -> JSONResponse:
        """Values the database can't take, such as a hidden NUL character in a search: the
        person's input, so a 400 that says so, not a crash."""
        log.info("http.bad_data", extra={"path": request.url.path, "error": type(exc).__name__})
        return JSONResponse(
            {
                "detail": "Something you sent can't be used: it has a character or value that "
                "isn't allowed. Please check it."
            },
            status_code=400,
        )

    for kind in (DataError, psycopg.DataError):
        app.add_exception_handler(kind, unusable_data)

    @app.exception_handler(RequestValidationError)
    async def invalid_request(_request: Request, exc: RequestValidationError) -> JSONResponse:
        """Which field is wrong and why, without echoing what was sent: a rejected password
        or a pasted secret never comes back in the reply (or in anything that logs it)."""
        return JSONResponse(
            {
                "detail": [
                    {
                        "loc": list(e.get("loc", ())),
                        "msg": e.get("msg", ""),
                        "type": e.get("type", ""),
                    }
                    for e in exc.errors()
                ]
            },
            status_code=422,
        )

    @app.middleware("http")
    async def request_log(
        request: Request, call_next: Callable[[Request], Awaitable[Response]]
    ) -> Response:
        """One log line per request, all lines tied together by a request id.

        Only the path is logged: query strings can hold one-time codes, and bodies hold
        passwords and customer data.
        """
        incoming = request.headers.get("x-request-id", "")
        request_id = incoming if REQUEST_ID_RE.match(incoming) else uuid.uuid4().hex[:16]
        try:
            slug = parse_host(request.headers.get("host", ""), settings.base_domain).slug
        except UnknownHostError:
            slug = None
        tokens = (request_id_var.set(request_id), tenant_var.set(slug), user_var.set(None))
        started = time.perf_counter()
        try:
            response = await call_next(request)
        except Exception:
            log.exception("http.error", extra={"method": request.method, "path": request.url.path})
            response = JSONResponse(
                {"detail": "Something went wrong. Please try again.", "request_id": request_id},
                status_code=500,
            )
        response.headers["X-Request-ID"] = request_id
        # The route runs in its own task, so it hands the user back through request.state.
        user_var.set(getattr(request.state, "user_id", None))
        log.info(
            "http.request",
            extra={
                "method": request.method,
                "path": request.url.path,
                "status": response.status_code,
                "duration_ms": round((time.perf_counter() - started) * 1000, 1),
            },
        )
        request_id_var.reset(tokens[0])
        tenant_var.reset(tokens[1])
        user_var.reset(tokens[2])
        return response

    if settings.allowed_origins:
        app.add_middleware(
            CORSMiddleware,
            allow_origins=list(settings.allowed_origins),
            allow_credentials=True,
            allow_methods=["GET", "POST", "PUT", "PATCH", "DELETE"],
            allow_headers=["Authorization", "Content-Type", "X-CSRF-Token"],
        )
    app.add_middleware(SecurityHeadersMiddleware)  # outermost: every response gets the headers

    @app.get("/api/health", response_model=HealthResponse, tags=["system"])
    def health() -> HealthResponse:
        return HealthResponse(status="ok")

    @app.get("/api/version", response_model=VersionResponse, tags=["system"])
    def version() -> VersionResponse:
        return VersionResponse(
            name=settings.app_name,
            version=settings.version,
            environment=settings.environment.value,
        )

    app.include_router(auth_api.router)
    app.include_router(users_api.router)
    app.include_router(documents_api.router)
    app.include_router(quickbooks_api.router)
    app.include_router(lookups_api.router)
    app.include_router(money_api.router)
    app.include_router(ai_api.router)
    if settings.frontend_dir:
        serve_frontend(app, Path(settings.frontend_dir))
    return app


# Built files whose names carry a content hash: they never change, so browsers keep them.
FOREVER = "public, max-age=31536000, immutable"


def serve_frontend(app: FastAPI, dist: Path) -> None:
    """The built web app, from the same server as the API, so its pages get the same security
    headers. Unknown paths get index.html: the app's own router shows the right screen."""
    root = dist.resolve()
    index = root / "index.html"
    if not index.is_file():
        raise RuntimeError(f"PARTTRAIL_FRONTEND_DIR has no index.html: {root}")

    @app.get("/{path:path}", include_in_schema=False)
    def frontend(path: str) -> Response:
        if path == "api" or path.startswith("api/"):
            return JSONResponse({"detail": "Not Found"}, status_code=404)
        wanted = (root / path).resolve()
        if path and wanted.is_file() and wanted.is_relative_to(root) and wanted != index:
            cache = FOREVER if path.startswith("assets/") else "public, max-age=3600"
            return FileResponse(wanted, headers={"cache-control": cache})
        # The page itself is always fetched fresh, so a new release shows at once.
        return FileResponse(index, headers={"cache-control": "no-cache"})
