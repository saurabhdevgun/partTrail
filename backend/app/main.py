"""FastAPI application factory."""

from __future__ import annotations

from collections.abc import AsyncIterator, Awaitable, Callable
from contextlib import asynccontextmanager

import httpx
from fastapi import FastAPI, Request, Response
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse
from pydantic import BaseModel

from app.api import auth as auth_api
from app.api import quickbooks as quickbooks_api
from app.api import users as users_api
from app.core.config import Settings, get_settings
from app.core.security_headers import SecurityHeadersMiddleware
from app.db.session import make_engine
from app.security import build_audit_signer, build_cipher
from app.tenancy import UnknownHostError, parse_host

# Load balancers and uptime checks call these by IP address, so they skip the host check.
HOST_CHECK_EXEMPT = frozenset({"/api/health"})


class HealthResponse(BaseModel):
    status: str


class VersionResponse(BaseModel):
    name: str
    version: str
    environment: str


def create_app(settings: Settings | None = None) -> FastAPI:
    settings = settings or get_settings()
    # API docs are useful in development but leak the API surface in production.
    docs = not settings.is_production

    @asynccontextmanager
    async def lifespan(application: FastAPI) -> AsyncIterator[None]:
        yield
        application.state.http.close()
        application.state.engine.dispose()

    app = FastAPI(
        lifespan=lifespan,
        title=settings.app_name,
        version=settings.version,
        docs_url="/api/docs" if docs else None,
        redoc_url=None,
        openapi_url="/api/openapi.json" if docs else None,
    )
    app.state.settings = settings
    app.state.engine = make_engine(settings)  # connects lazily, on first use
    app.state.cipher = build_cipher(settings)
    app.state.audit_signer = build_audit_signer(settings)
    app.state.http = httpx.Client(follow_redirects=False)  # for Intuit; swapped out in tests

    @app.middleware("http")
    async def only_our_hosts(
        request: Request, call_next: Callable[[Request], Awaitable[Response]]
    ) -> Response:
        if request.url.path not in HOST_CHECK_EXEMPT:
            try:
                parse_host(request.headers.get("host", ""), settings.base_domain)
            except UnknownHostError:
                return JSONResponse({"detail": "Unknown host."}, status_code=400)
        return await call_next(request)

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
    app.include_router(quickbooks_api.router)
    return app
