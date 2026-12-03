"""Token-bucket rate limiting.

Each caller has a bucket holding up to `capacity` tokens that refills continuously at
`rate_per_sec`. Every request spends one token. An empty bucket means "slow down" and
tells the caller how long until the next token. This allows short bursts while still
enforcing a sustained rate, which a simple "N per minute" counter cannot do.

Two backends share one interface:
  * InMemoryTokenBucket - per process, zero setup (development, tests)
  * RedisTokenBucket    - shared by every API process; the check-and-spend happens in a
                          single Lua script, so it is atomic under concurrency
"""
import threading
import time
from dataclasses import dataclass
from functools import lru_cache

from django.conf import settings


@dataclass(frozen=True)
class Decision:
    allowed: bool
    retry_after: float  # seconds until a token is available (0 when allowed)


class InMemoryTokenBucket:
    def __init__(self, clock=time.monotonic):
        self._clock = clock
        self._buckets = {}
        self._lock = threading.Lock()

    def check(self, key: str, *, capacity: float, rate_per_sec: float) -> Decision:
        now = self._clock()
        with self._lock:
            tokens, last = self._buckets.get(key, (float(capacity), now))
            tokens = min(capacity, tokens + (now - last) * rate_per_sec)
            if tokens >= 1:
                tokens -= 1
                decision = Decision(True, 0.0)
            else:
                decision = Decision(False, (1 - tokens) / rate_per_sec)
            self._buckets[key] = (tokens, now)
            return decision


_REDIS_SCRIPT = """
local capacity = tonumber(ARGV[1])
local rate = tonumber(ARGV[2])
local t = redis.call('TIME')
local now = tonumber(t[1]) + tonumber(t[2]) / 1000000
local data = redis.call('HMGET', KEYS[1], 'tokens', 'ts')
local tokens = tonumber(data[1])
local ts = tonumber(data[2])
if tokens == nil then
  tokens = capacity
  ts = now
end
tokens = math.min(capacity, tokens + (now - ts) * rate)
local allowed = 0
local retry = 0
if tokens >= 1 then
  tokens = tokens - 1
  allowed = 1
else
  retry = (1 - tokens) / rate
end
redis.call('HSET', KEYS[1], 'tokens', tostring(tokens), 'ts', tostring(now))
redis.call('EXPIRE', KEYS[1], math.ceil(capacity / rate) + 1)
return {allowed, tostring(retry)}
"""


class RedisTokenBucket:
    def __init__(self, client):
        self._script = client.register_script(_REDIS_SCRIPT)

    def check(self, key: str, *, capacity: float, rate_per_sec: float) -> Decision:
        allowed, retry_after = self._script(
            keys=[f"ratelimit:{key}"], args=[capacity, rate_per_sec]
        )
        return Decision(bool(int(allowed)), float(retry_after))


@lru_cache(maxsize=None)
def _build(backend: str):
    if backend == "redis":
        from .redis_queue import get_redis

        return RedisTokenBucket(get_redis())
    if backend == "memory":
        return InMemoryTokenBucket()
    return None  # "off"


def get_limiter():
    return _build(settings.RATE_LIMIT_BACKEND)


def reset_limiters() -> None:
    """Forget all in-memory buckets (used by tests)."""
    _build.cache_clear()
