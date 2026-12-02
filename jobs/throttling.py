"""Per-client request throttling.

DRF's cache backend is used for atomic-ish counters. Configure a shared Redis cache
in production so limits apply across API processes; LocMemCache is development-only.
"""
from rest_framework.throttling import SimpleRateThrottle


class ClientRateThrottle(SimpleRateThrottle):
    scope = "client"

    def get_cache_key(self, request, view):
        client = getattr(request, "user", None)
        if not client or not getattr(client, "is_authenticated", False):
            return None
        ident = str(client.pk)
        return self.cache_format % {"scope": self.scope, "ident": ident}

    def get_rate(self):
        # Each client controls its own configured requests-per-minute quota.
        return None

    def allow_request(self, request, view):
        client = getattr(request, "user", None)
        if not client or not getattr(client, "is_authenticated", False):
            return False
        self.rate = f"{client.rate_limit_per_minute}/minute"
        self.num_requests, self.duration = self.parse_rate(self.rate)
        return super().allow_request(request, view)
