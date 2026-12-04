"""Prometheus metrics.

Each kind of process owns its own registry and exposes it separately:
  * API    -> GET /metrics on the Django server (HTTP stats, submissions, plus queue state
              read from Postgres/Redis at scrape time)
  * worker -> its own small HTTP server (job outcomes, durations, queue wait)
  * relay  -> its own small HTTP server (sweeps, promotions, publications)

Label values are always bounded (route patterns, handler names, fixed outcomes). Never
label by job id, client id or raw job_type: unbounded labels would blow up Prometheus.
"""
import logging
import socket

from django.conf import settings
from prometheus_client import CollectorRegistry, Counter, Gauge, Histogram, start_http_server
from prometheus_client.core import GaugeMetricFamily
from prometheus_client.registry import Collector
from redis.exceptions import ResponseError

from .redis_queue import LANES, get_redis, stream_for_lane

logger = logging.getLogger(__name__)

API_REGISTRY = CollectorRegistry()
WORKER_REGISTRY = CollectorRegistry()
RELAY_REGISTRY = CollectorRegistry()

# ---- API ---------------------------------------------------------------------------
HTTP_REQUESTS = Counter(
    "taskqueue_http_requests_total", "HTTP requests handled by the API",
    ["method", "route", "status"], registry=API_REGISTRY,
)
HTTP_LATENCY = Histogram(
    "taskqueue_http_request_duration_seconds", "API request latency",
    ["method", "route"], registry=API_REGISTRY,
    buckets=(0.005, 0.01, 0.025, 0.05, 0.1, 0.25, 0.5, 1, 2.5, 5),
)
JOBS_SUBMITTED = Counter(
    "taskqueue_jobs_submitted_total", "Job submissions by result (created, replayed, conflict)",
    ["result"], registry=API_REGISTRY,
)
RATE_LIMITED = Counter(
    "taskqueue_rate_limited_total", "Requests rejected by the rate limiter",
    ["caller"], registry=API_REGISTRY,
)

# ---- worker ------------------------------------------------------------------------
JOBS_PROCESSED = Counter(
    "taskqueue_jobs_processed_total",
    "Job attempts by outcome (succeeded, failed, dead, lease_expired, lease_lost)",
    ["job_type", "outcome"], registry=WORKER_REGISTRY,
)
JOB_DURATION = Histogram(
    "taskqueue_job_duration_seconds", "Time spent running a job handler",
    ["job_type"], registry=WORKER_REGISTRY,
    buckets=(0.01, 0.05, 0.1, 0.5, 1, 2.5, 5, 10, 30, 60, 120, 300),
)
JOB_QUEUE_WAIT = Histogram(
    "taskqueue_job_queue_wait_seconds", "Time between a job becoming due and a worker starting it",
    registry=WORKER_REGISTRY,
    buckets=(0.05, 0.1, 0.5, 1, 2, 5, 10, 30, 60, 120, 300, 600),
)
WORKER_BUSY = Gauge(
    "taskqueue_worker_busy", "1 while this worker is running a job", registry=WORKER_REGISTRY
)
WORKER_ERRORS = Counter(
    "taskqueue_worker_errors_total", "Messages the worker could not process (left for redelivery)",
    registry=WORKER_REGISTRY,
)

# ---- relay -------------------------------------------------------------------------
RELAY_SWEEPS = Counter(
    "taskqueue_relay_sweeps_total", "Relay sweeps (swept, or skipped because another relay held the lock)",
    ["result"], registry=RELAY_REGISTRY,
)
RELAY_PROMOTED = Counter(
    "taskqueue_relay_promoted_total", "Failed jobs moved back to queued for retry",
    registry=RELAY_REGISTRY,
)
RELAY_PUBLISHED = Counter(
    "taskqueue_relay_published_total", "Jobs the relay published to the broker",
    registry=RELAY_REGISTRY,
)


class QueueStateCollector(Collector):
    """Reads the current state of the queue when Prometheus scrapes (not on every request)."""

    def describe(self):
        return []

    def collect(self):
        yield from self._database_metrics()
        yield from self._redis_metrics()

    def _database_metrics(self):
        from django.db.models import Count, Min
        from django.utils import timezone

        from .models import Job

        try:
            now = timezone.now()
            counts = {status: 0 for status in Job.Status.values}
            for row in Job.objects.values("status").annotate(n=Count("id")):
                counts[row["status"]] = row["n"]
            oldest_due = Job.objects.filter(
                status=Job.Status.QUEUED, run_at__lte=now
            ).aggregate(oldest=Min("run_at"))["oldest"]
            unpublished = Job.objects.filter(
                status=Job.Status.QUEUED, enqueued_at__isnull=True, run_at__lte=now
            ).count()
        except Exception:
            logger.exception("could not read queue state from the database")
            return

        by_status = GaugeMetricFamily("taskqueue_jobs", "Jobs currently in each status", labels=["status"])
        for status, n in counts.items():
            by_status.add_metric([status], n)
        yield by_status
        yield GaugeMetricFamily(
            "taskqueue_oldest_due_job_age_seconds",
            "Age of the longest-waiting job that is due to run (0 when nothing is waiting)",
            value=(now - oldest_due).total_seconds() if oldest_due else 0,
        )
        yield GaugeMetricFamily(
            "taskqueue_jobs_unpublished",
            "Due queued jobs not yet published to the broker (a growing number means the relay is unhealthy)",
            value=unpublished,
        )

    def _redis_metrics(self):
        length = GaugeMetricFamily("taskqueue_stream_length", "Messages in each priority stream", labels=["lane"])
        pending = GaugeMetricFamily(
            "taskqueue_stream_pending", "Delivered but unacknowledged messages per lane", labels=["lane"]
        )
        try:
            client = get_redis()
            for lane in LANES:
                stream = stream_for_lane(lane)
                length.add_metric([lane], client.xlen(stream))
                try:
                    pending.add_metric([lane], client.xpending(stream, settings.JOB_CONSUMER_GROUP)["pending"])
                except ResponseError:  # stream or group not created yet
                    pending.add_metric([lane], 0)
            up = 1
        except Exception:
            logger.warning("Redis unreachable while collecting metrics")
            up = 0
        yield GaugeMetricFamily("taskqueue_redis_up", "1 if the API can reach Redis", value=up)
        if up:
            yield length
            yield pending


API_REGISTRY.register(QueueStateCollector())


def _port_is_free(port: int) -> bool:
    # Probe with a plain bind. (The metrics server itself sets SO_REUSEADDR, which on
    # Windows would let two workers silently share one port.)
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as probe:
        try:
            probe.bind(("0.0.0.0", port))
        except OSError:
            return False
    return True


def start_metrics_server(registry, first_port: int, attempts: int = 5):
    """Serve `registry` on the first free port from first_port. Returns the port, or None."""
    for port in range(first_port, first_port + attempts):
        if _port_is_free(port):
            start_http_server(port, registry=registry)
            return port
    return None
