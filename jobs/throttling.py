import logging

from django.conf import settings
from rest_framework.throttling import BaseThrottle

from .metrics import RATE_LIMITED
from .models import Client
from .ratelimit import get_limiter

logger = logging.getLogger(__name__)


class ClientRateThrottle(BaseThrottle):
    """Per-client token bucket (per-IP for anonymous callers). Answers 429 + Retry-After."""

    def __init__(self):
        self._retry_after = None

    def allow_request(self, request, view):
        limiter = get_limiter()
        if limiter is None:  # RATE_LIMIT_BACKEND = "off"
            return True

        client = request.auth if isinstance(request.auth, Client) else None
        if client is not None:
            key, per_minute, burst = f"client:{client.pk}", client.rate_per_minute, client.burst
        else:
            key = f"anon:{self.get_ident(request)}"
            per_minute, burst = settings.RATE_LIMIT_ANON_PER_MINUTE, settings.RATE_LIMIT_ANON_BURST

        try:
            decision = limiter.check(key, capacity=burst, rate_per_sec=per_minute / 60)
        except Exception:
            # Fail open: a broken limiter must not take the whole API down.
            logger.exception("rate limiter unavailable; allowing request")
            return True

        self._retry_after = None if decision.allowed else decision.retry_after
        if not decision.allowed:
            RATE_LIMITED.labels(caller="client" if client is not None else "anon").inc()
        return decision.allowed

    def wait(self):
        return self._retry_after
