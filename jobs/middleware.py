import time

from .metrics import HTTP_LATENCY, HTTP_REQUESTS


class MetricsMiddleware:
    """Counts and times every API request, labelled by URL *pattern* (never the raw path)."""

    def __init__(self, get_response):
        self.get_response = get_response

    def __call__(self, request):
        started = time.perf_counter()
        response = self.get_response(request)
        if request.path != "/metrics":
            match = getattr(request, "resolver_match", None)
            route = match.route if match and match.route else "unmatched"
            HTTP_REQUESTS.labels(request.method, route, str(response.status_code)).inc()
            HTTP_LATENCY.labels(request.method, route).observe(time.perf_counter() - started)
        return response
