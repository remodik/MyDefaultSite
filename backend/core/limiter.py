"""Shared SlowAPI storage and trusted client address resolution."""

import logging
import os

from core.transport import client_rate_key
from dotenv import load_dotenv
from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse
from redis.backoff import NoBackoff
from redis.exceptions import RedisError
from redis.retry import Retry
from slowapi import Limiter, _rate_limit_exceeded_handler
from slowapi.errors import RateLimitExceeded

load_dotenv()

REDIS_URL = os.getenv("REDIS_URL", "").strip()
REDIS_TIMEOUTS = {"socket_connect_timeout": 1.0, "socket_timeout": 1.0}


def client_ip(request: Request) -> str:
    return client_rate_key(request.scope, request.headers)


limiter = Limiter(
    key_func=client_ip,
    storage_uri=REDIS_URL or "memory://",
    storage_options={**REDIS_TIMEOUTS, "retry": Retry(NoBackoff(), 0)} if REDIS_URL else {},
)

logger = logging.getLogger(__name__)


async def redis_unavailable(request: Request, exc: RedisError) -> JSONResponse:
    logger.error("Redis rate-limit storage failed (%s)", type(exc).__name__)
    return JSONResponse({"detail": "Rate-limit storage temporarily unavailable"}, status_code=503,
                        headers={"Retry-After": "5"})


def configure_rate_limits(app: FastAPI) -> None:
    app.state.limiter = limiter
    app.add_exception_handler(RateLimitExceeded, _rate_limit_exceeded_handler)
    app.add_exception_handler(RedisError, redis_unavailable)
