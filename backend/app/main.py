from __future__ import annotations

from collections.abc import Awaitable, Callable
from contextlib import asynccontextmanager

from fastapi import FastAPI, HTTPException, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse
from starlette.responses import Response

from app.api.v1 import chat, health, hubs, memory, screen, security, tools_and_agents
from app.core.config import get_settings
from app.core.database import init_db
from app.core.logging import logger
from app.security.auth import require_owner_auth

settings = get_settings()


@asynccontextmanager
async def lifespan(_app: FastAPI):
    init_db()
    logger.info("ORBIT API v%s initialized (local-first mode).", settings.app_version)
    yield
    logger.info("ORBIT API shutting down.")


def create_app() -> FastAPI:
    application = FastAPI(
        title="ORBIT API",
        version=settings.app_version,
        description="ORBIT Personal AI Operating System — Local-first Hybrid Intelligence Core",
        lifespan=lifespan,
    )

    application.add_middleware(
        CORSMiddleware,
        allow_origins=settings.cors_origins,
        allow_credentials=True,
        allow_methods=["*"],
        allow_headers=["*"],
    )

    @application.middleware("http")
    async def enforce_api_token(
        request: Request,
        call_next: Callable[[Request], Awaitable[Response]],
    ) -> Response:
        if (
            request.method != "OPTIONS"
            and request.url.path.startswith("/api/v1/")
            and request.url.path not in {"/api/v1/health", "/api/v1/pairing/verify"}
        ):
            try:
                require_owner_auth(request)
            except HTTPException as exc:
                return JSONResponse(
                    status_code=exc.status_code,
                    content={"detail": exc.detail},
                    headers=exc.headers,
                )
        return await call_next(request)

    application.include_router(health.router, prefix="/api/v1", tags=["health"])
    application.include_router(security.router, prefix="/api/v1", tags=["security"])
    application.include_router(chat.router, prefix="/api/v1", tags=["chat"])
    application.include_router(memory.router, prefix="/api/v1", tags=["memory"])
    application.include_router(screen.router, prefix="/api/v1", tags=["screen-capture"])
    application.include_router(tools_and_agents.router, prefix="/api/v1", tags=["tools-and-agents"])
    application.include_router(hubs.router, prefix="/api/v1", tags=["productivity-hubs"])

    @application.get("/")
    async def root():
        return {
            "name": settings.app_name,
            "version": settings.app_version,
            "status": "running",
            "docs": "/docs",
        }

    return application


app = create_app()
