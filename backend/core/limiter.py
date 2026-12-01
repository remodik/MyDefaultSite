"""Shared SlowAPI storage and trusted client address resolution."""

import ipaddress
import logging
import os
from functools import lru_cache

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


@lru_cache(maxsize=8)
def _trusted_networks(config: str) -> tuple[ipaddress.IPv4Network | ipaddress.IPv6Network, ...]:
    networks = []
    for value in config.split(","):
        try:
            networks.append(ipaddress.ip_network(value.strip(), strict=False))
        except ValueError:
            continue
    return tuple(networks)


def trusted_proxy_networks() -> tuple[ipaddress.IPv4Network | ipaddress.IPv6Network, ...]:
    return _trusted_networks(os.getenv("TRUSTED_PROXIES", ""))


def client_ip(request: Request) -> str:
    client = request.client
    if client is None:
        return "unknown"
    if client.port == 0:
        return client.host

    trusted = trusted_proxy_networks()
    try:
        peer = ipaddress.ip_address(client.host)
        if any(peer in network for network in trusted):
            forwarded = ",".join(request.headers.getlist("X-Forwarded-For"))
            for value in reversed(forwarded.split(",")):
                address = ipaddress.ip_address(value.strip())
                if not any(address in network for network in trusted):
                    return str(address)
    except ValueError:
        pass
    return client.host or "unknown"


limiter = Limiter(
    key_func=client_ip,
    storage_uri=REDIS_URL or "memory://",
    storage_options={**REDIS_TIMEOUTS, "retry": Retry(NoBackoff(), 0)} if REDIS_URL else {},
)

logger = logging.getLogger(__name__)


async def redis_unavailable(request: Request, exc: RedisError) -> JSONResponse:
    logger.error("Redis rate-limit storage failed (%s)", type(exc).__name__)
    return JSONResponse({"detail": "Rate-limit storage temporarily unavailable"}, status_code=503)


def configure_rate_limits(app: FastAPI) -> None:
    app.state.limiter = limiter
    app.add_exception_handler(RateLimitExceeded, _rate_limit_exceeded_handler)
    app.add_exception_handler(RedisError, redis_unavailable)
