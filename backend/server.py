"""ASGI entry point for the site API."""

import logging
from contextlib import asynccontextmanager

from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware
from fastapi.staticfiles import StaticFiles

from admin.routers import router as admin_router
from auth.routers import router as auth_router
from automute.routers import attach_routes as attach_automute_routes
from billing.routers import router as billing_router
from chat.routers import router as chat_router
from content.routers import router as content_router
from core.config import (
    ALLOWED_ORIGINS,
    AVATARS_DIR,
    ENVIRONMENT,
    get_license_admin_secret,
)
from core.limiter import REDIS_URL, configure_rate_limits, trusted_proxy_networks
from core.security import get_current_admin, protect_web_session
from courses.routers import router as courses_router
from license.routers import license_router
from licensing.admin_routes import admin_router as licensing_admin_router
from licensing.admin_routes import ui_router as licensing_ui_router
from licensing.client_routes import client_router as licensing_client_router
from licensing.portal_routes import portal_router, portal_ui_router
from licensing.security import monitor
from projects.routers import router as projects_router
from vault.mcp_server import attach_mcp, mcp_lifespan
from vault.routers import attach_routes as attach_vault_routes
from vault.runtime import vault_lifespan

logger = logging.getLogger(__name__)


@asynccontextmanager
async def lifespan(app: FastAPI):
    app.state.license_admin_secret = get_license_admin_secret()
    if ENVIRONMENT in {"production", "prod"} and not REDIS_URL:
        logger.warning("REDIS_URL is unset in production. Rate limits and licensing counters are per worker.")
    try:
        async with vault_lifespan(app), mcp_lifespan(app):
            yield
    finally:
        del app.state.license_admin_secret
        await monitor.close()


app = FastAPI(lifespan=lifespan)
configure_rate_limits(app)
app.middleware("http")(protect_web_session)
app.add_middleware(
    CORSMiddleware,
    allow_origins=ALLOWED_ORIGINS,
    allow_origin_regex=r"https://(www\.)?remod3\.ru",
    allow_credentials=True,
    allow_methods=["GET", "POST", "PUT", "PATCH", "DELETE", "OPTIONS"],
    allow_headers=[
        "Accept", "Authorization", "Content-Type", "Last-Event-ID", "MCP-Protocol-Version",
        "MCP-Session-Id", "Range", "X-Admin-Secret", "X-CSRF-Token",
    ],
)

app.include_router(license_router)
app.include_router(licensing_client_router)
app.include_router(licensing_admin_router)
app.include_router(licensing_ui_router)
app.include_router(portal_router)
app.include_router(portal_ui_router)
AVATARS_DIR.mkdir(parents=True, exist_ok=True)
app.mount("/uploads/avatars", StaticFiles(directory=AVATARS_DIR), name="avatars")

app.include_router(auth_router)
app.include_router(projects_router)
app.include_router(chat_router)
app.include_router(content_router)
app.include_router(courses_router)
app.include_router(billing_router)
app.include_router(admin_router)
attach_automute_routes(app)
attach_vault_routes(app, get_current_admin)
attach_mcp(app)


if __name__ == "__main__":
    import os

    import uvicorn

    uvicorn.run(
        app,
        host="0.0.0.0",
        port=int(os.getenv("PORT") or "8000"),
        forwarded_allow_ips=[str(network) for network in trusted_proxy_networks()],
    )
