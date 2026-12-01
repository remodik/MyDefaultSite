"""Automatic protective triggers (kill switch) for the licensing subsystem.

Beyond the admin's manual suspend/revoke, this watches live traffic and
auto-suspends a license (reversible) when it looks compromised:

* **scrape_rate** — too many requests from one key in a short window.
* **multi_fingerprint** — one key used from several hardware fingerprints at
  once (a leaked key).
* **repeated_failures** — a burst of bad payloads / unknown entrypoints.

Detection uses expiring Redis windows shared by all workers when REDIS_URL is
set, or bounded per-worker windows otherwise. Enforcement is the persisted
license status. On any trigger we: flip status to ``suspended`` (never ``revoked`` —
that stays a human decision), record a :class:`LicSecurityFlag`, invalidate
runtime caches, and fire an admin webhook.
"""

from __future__ import annotations

import hashlib
import json
import os
import threading
import time
from collections import OrderedDict, deque
from dataclasses import dataclass, field
from uuid import uuid4

import httpx
from core.limiter import REDIS_TIMEOUTS, REDIS_URL
from core.time import utc_now
from licensing.models import LicLicense, LicSecurityFlag
from redis.asyncio import Redis
from redis.asyncio.retry import Retry
from redis.backoff import NoBackoff
from sqlalchemy.ext.asyncio import AsyncSession


def _int_env(name: str, default: int) -> int:
    try:
        value = int(os.getenv(name, str(default)))
        return value if value > 0 else default
    except ValueError:
        return default


RATE_LIMIT_MAX = _int_env("LICENSING_RATE_LIMIT_MAX", 60)
RATE_LIMIT_WINDOW = _int_env("LICENSING_RATE_LIMIT_WINDOW", 60)

SCRAPE_MAX = _int_env("LICENSING_SCRAPE_MAX", 200)
SCRAPE_WINDOW = _int_env("LICENSING_SCRAPE_WINDOW", 60)
MULTI_FP_MAX = _int_env("LICENSING_MULTI_FP_MAX", 2)
MULTI_FP_WINDOW = _int_env("LICENSING_MULTI_FP_WINDOW", 300)
FAILURE_MAX = _int_env("LICENSING_FAILURE_MAX", 12)
FAILURE_WINDOW = _int_env("LICENSING_FAILURE_WINDOW", 120)

ALERT_WEBHOOK = os.getenv("LICENSING_ALERT_WEBHOOK", "")
_MAX_MEMORY_KEYS = 4096

_RECORD_EVENT = """
local clock = redis.call('TIME')
local now = clock[1] * 1000 + math.floor(clock[2] / 1000)
local window = tonumber(ARGV[1])
redis.call('ZREMRANGEBYSCORE', KEYS[1], '-inf', '(' .. tostring(now - window))
redis.call('ZADD', KEYS[1], now, ARGV[2])
redis.call('PEXPIRE', KEYS[1], window)
"""

_WINDOW_COUNTS = """
local clock = redis.call('TIME')
local now = clock[1] * 1000 + math.floor(clock[2] / 1000)
local counts = {}
for i, key in ipairs(KEYS) do
    counts[i] = redis.call('ZCOUNT', key, now - tonumber(ARGV[i]), '+inf')
end
return counts
"""


@dataclass
class _KeyState:
    last_seen: float
    requests: deque[float] = field(default_factory=deque)
    failures: deque[float] = field(default_factory=deque)
    fingerprints: OrderedDict[str, float] = field(default_factory=OrderedDict)

    def prune(self, now: float) -> None:
        _prune(self.requests, max(RATE_LIMIT_WINDOW, SCRAPE_WINDOW), now)
        _prune(self.failures, FAILURE_WINDOW, now)
        cutoff = now - MULTI_FP_WINDOW
        while self.fingerprints and next(iter(self.fingerprints.values())) < cutoff:
            self.fingerprints.popitem(last=False)


def _prune(dq: deque[float], window: float, now: float) -> None:
    cutoff = now - window
    while dq and dq[0] < cutoff:
        dq.popleft()


class SecurityMonitor:
    """Sliding-window anomaly detector with shared or bounded local storage."""

    def __init__(self, redis_url: str = "") -> None:
        self._redis = (
            Redis.from_url(
                redis_url.replace("redis+unix://", "unix://", 1),
                **REDIS_TIMEOUTS,
                retry=Retry(NoBackoff(), 0),
            )
            if redis_url else None
        )
        self._state: OrderedDict[str, _KeyState] = OrderedDict()
        self._lock = threading.Lock()

    @staticmethod
    def _redis_key(key_hash: str, activity: str) -> str:
        return f"remod3:licensing:security:{{{key_hash}}}:{activity}"

    async def _record_redis(self, key_hash: str, activity: str, window: int, member: str) -> None:
        assert self._redis is not None
        await self._redis.eval(_RECORD_EVENT, 1, self._redis_key(key_hash, activity), window * 1000, member)

    async def _redis_counts(self, key_hash: str, *windows: tuple[str, int]) -> list[int]:
        assert self._redis is not None
        keys = [self._redis_key(key_hash, activity) for activity, _ in windows]
        durations = [seconds * 1000 for _, seconds in windows]
        return await self._redis.eval(_WINDOW_COUNTS, len(keys), *keys, *durations)

    def _expire_memory(self, now: float) -> None:
        cutoff = now - max(RATE_LIMIT_WINDOW, SCRAPE_WINDOW, FAILURE_WINDOW, MULTI_FP_WINDOW)
        while self._state and next(iter(self._state.values())).last_seen < cutoff:
            self._state.popitem(last=False)

    def _lookup_memory(self, key_hash: str, now: float) -> _KeyState | None:
        self._expire_memory(now)
        state = self._state.get(key_hash)
        if state is not None:
            state.prune(now)
        return state

    def _touch_memory(self, key_hash: str, now: float) -> _KeyState:
        state = self._lookup_memory(key_hash, now)
        if state is None:
            state = _KeyState(last_seen=now)
            self._state[key_hash] = state
            if len(self._state) > _MAX_MEMORY_KEYS:
                self._state.popitem(last=False)
        else:
            state.last_seen = now
            self._state.move_to_end(key_hash)
        return state

    async def record_request(self, key_hash: str) -> None:
        window = max(RATE_LIMIT_WINDOW, SCRAPE_WINDOW)
        if self._redis is not None:
            await self._record_redis(key_hash, "requests", window, uuid4().hex)
            return
        with self._lock:
            now = time.monotonic()
            self._touch_memory(key_hash, now).requests.append(now)

    async def over_rate_limit(self, key_hash: str) -> bool:
        if self._redis is not None:
            (count,) = await self._redis_counts(key_hash, ("requests", RATE_LIMIT_WINDOW))
            return count > RATE_LIMIT_MAX
        with self._lock:
            now = time.monotonic()
            state = self._lookup_memory(key_hash, now)
            return state is not None and sum(ts >= now - RATE_LIMIT_WINDOW for ts in state.requests) > RATE_LIMIT_MAX

    async def record_failure(self, key_hash: str) -> None:
        if self._redis is not None:
            await self._record_redis(key_hash, "failures", FAILURE_WINDOW, uuid4().hex)
            return
        with self._lock:
            now = time.monotonic()
            self._touch_memory(key_hash, now).failures.append(now)

    async def record_fingerprint(self, key_hash: str, fingerprint: str | None) -> None:
        if not fingerprint:
            return
        if self._redis is not None:
            member = hashlib.sha256(fingerprint.encode()).hexdigest()
            await self._record_redis(key_hash, "fingerprints", MULTI_FP_WINDOW, member)
            return
        with self._lock:
            now = time.monotonic()
            fingerprints = self._touch_memory(key_hash, now).fingerprints
            fingerprints[fingerprint] = now
            fingerprints.move_to_end(fingerprint)

    async def anomalies(self, key_hash: str) -> list[tuple[str, dict]]:
        """Return the list of currently-tripped anomalies for a key."""
        if self._redis is not None:
            requests, failures, fingerprints = await self._redis_counts(
                key_hash, ("requests", SCRAPE_WINDOW), ("failures", FAILURE_WINDOW), ("fingerprints", MULTI_FP_WINDOW),
            )
        else:
            with self._lock:
                now = time.monotonic()
                state = self._lookup_memory(key_hash, now)
                if state is None:
                    return []
                requests = sum(ts >= now - SCRAPE_WINDOW for ts in state.requests)
                failures = len(state.failures)
                fingerprints = len(state.fingerprints)

        found: list[tuple[str, dict]] = []
        if requests > SCRAPE_MAX:
            found.append(("scrape_rate", {"count": requests, "window_s": SCRAPE_WINDOW}))
        if failures > FAILURE_MAX:
            found.append(("repeated_failures", {"count": failures, "window_s": FAILURE_WINDOW}))
        if fingerprints >= MULTI_FP_MAX:
            found.append(("multi_fingerprint", {"fingerprints": fingerprints, "window_s": MULTI_FP_WINDOW}))
        return found

    async def reset(self, key_hash: str) -> None:
        if self._redis is not None:
            await self._redis.delete(*(self._redis_key(key_hash, activity) for activity in ("requests", "failures", "fingerprints")))
            return
        with self._lock:
            self._state.pop(key_hash, None)

    async def close(self) -> None:
        if self._redis is not None:
            await self._redis.aclose()


monitor = SecurityMonitor(REDIS_URL)


async def send_alert(text: str) -> None:
    """Fire-and-forget webhook alert (Discord ``content`` / Slack ``text``)."""
    if not ALERT_WEBHOOK:
        return
    try:
        async with httpx.AsyncClient(timeout=5.0) as client:
            await client.post(ALERT_WEBHOOK, json={"content": text, "text": text})
    except Exception:  # noqa: BLE001 - alerts must never break the request path
        pass


async def evaluate(session: AsyncSession, license_row: LicLicense) -> str | None:
    """Check anomalies for a license and auto-suspend if any tripped.

    Returns the flag type that triggered a suspend, or ``None``. Safe to call
    on every request; it no-ops unless a threshold is crossed and the license
    is currently ``active``.
    """
    anomalies = await monitor.anomalies(license_row.key_hash)
    if not anomalies:
        return None

    triggered: str | None = None
    for flag_type, details in anomalies:
        flag = LicSecurityFlag(
            license_id=license_row.id,
            flag_type=flag_type,
            detected_at=utc_now(),
            details=json.dumps(details, ensure_ascii=False),
            auto_action="suspended" if license_row.status == "active" else None,
            resolved=False,
        )
        session.add(flag)
        if license_row.status == "active" and triggered is None:
            triggered = flag_type

    if triggered:
        license_row.status = "suspended"
        license_row.note = f"auto-suspend: {triggered}"
        try:
            from licensing.runtime import runtime

            runtime.invalidate_license(license_row.id)
        except Exception:  # noqa: BLE001
            pass
        await send_alert(
            f"⚠️ Licensing auto-suspend: license #{license_row.id} "
            f"(…{license_row.key_last4}) flagged **{triggered}**. "
            f"Review in the admin panel → Security events."
        )
    return triggered
