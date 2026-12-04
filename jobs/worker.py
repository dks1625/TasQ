"""Queue worker.

Delivery is at-least-once, so everything here is written to be safe when a message
arrives twice, late, or after the worker that owned it died. The database is the
source of truth; the Redis message is only a "go look at this job" nudge.

Message lifecycle:
    XREADGROUP -> claim job in DB (queued -> running, lease) -> run handler
               -> record result in DB (only if we still hold the lease) -> XACK

A crash anywhere before XACK leaves the message in the Pending Entries List. After
the visibility timeout another worker reclaims it (XAUTOCLAIM), sees the expired
lease, fails that attempt (retry with backoff, or dead) and acks the message.
"""
import enum
import json
import logging
import signal
import time
import uuid

from django.conf import settings
from django.db import transaction
from django.utils import timezone
from redis.exceptions import ConnectionError as RedisConnectionError
from redis.exceptions import ResponseError
from redis.exceptions import TimeoutError as RedisTimeoutError

from .metrics import JOB_DURATION, JOB_QUEUE_WAIT, JOBS_PROCESSED, WORKER_BUSY, WORKER_ERRORS
from .models import Job
from .redis_queue import all_streams

logger = logging.getLogger(__name__)


class Outcome(enum.Enum):
    ACK = "ack"    # nothing more to do for this message
    KEEP = "keep"  # leave it pending; look again after the visibility timeout


class Worker:
    RECONNECT_MIN = 1.0   # seconds to wait after the first Redis failure
    RECONNECT_MAX = 30.0  # the wait doubles up to this limit

    def __init__(
        self,
        redis_client,
        *,
        consumer: str,
        handlers: dict,
        streams: list = None,
        group: str = None,
        batch_size: int = 1,
        block_ms: int = 2000,
        claim_idle_ms: int = None,
        reclaim_interval: float = 5.0,
        sleep=None,
    ):
        self.redis = redis_client
        self.consumer = consumer
        self.handlers = handlers
        self.streams = streams or all_streams()
        self.group = group or settings.JOB_CONSUMER_GROUP
        self.batch_size = batch_size
        self.block_ms = block_ms
        self.claim_idle_ms = (
            claim_idle_ms
            if claim_idle_ms is not None
            else settings.JOB_VISIBILITY_TIMEOUT_SECONDS * 1000
        )
        self.reclaim_interval = reclaim_interval
        self._stop = False
        self._group_ready = False
        self._sleep = sleep or self._interruptible_sleep

    # --- lifecycle ------------------------------------------------------------
    def install_signal_handlers(self) -> None:
        """Ctrl+C / SIGTERM: finish the current job, then exit cleanly."""

        def _request_stop(signum, frame):
            logger.info("worker %s: stop requested, finishing current job", self.consumer)
            self._stop = True

        signal.signal(signal.SIGINT, _request_stop)
        signal.signal(signal.SIGTERM, _request_stop)

    def stop(self) -> None:
        self._stop = True

    def ensure_group(self) -> None:
        for stream in self.streams:
            try:
                self.redis.xgroup_create(stream, self.group, id="0", mkstream=True)
            except ResponseError as exc:
                if "BUSYGROUP" not in str(exc):  # group already exists: fine
                    raise

    def run(self, max_jobs=None) -> int:
        """Main loop. Returns the number of messages handled.

        Redis outages do not kill the worker: it waits (1s, 2s, 4s ... up to 30s) and
        carries on once Redis is back, re-creating the consumer group if Redis lost it.
        """
        handled = 0
        last_reclaim = None
        backoff = self.RECONNECT_MIN
        logger.info("worker %s listening on %s (group %s)", self.consumer, self.streams, self.group)
        while not self._stop and (max_jobs is None or handled < max_jobs):
            try:
                if not self._group_ready:
                    self.ensure_group()
                    self._group_ready = True
                if last_reclaim is None or time.monotonic() - last_reclaim >= self.reclaim_interval:
                    handled += self._reclaim_stale()
                    last_reclaim = time.monotonic()
                    if max_jobs is not None and handled >= max_jobs:
                        break
                handled += self._read_new()
                backoff = self.RECONNECT_MIN  # a healthy iteration resets the wait
            except (RedisConnectionError, RedisTimeoutError) as exc:
                self._group_ready = False
                logger.warning(
                    "worker %s: Redis unavailable (%s); retrying in %.0fs", self.consumer, exc, backoff
                )
                self._sleep(backoff)
                backoff = min(backoff * 2, self.RECONNECT_MAX)
            except ResponseError as exc:
                if "NOGROUP" not in str(exc):
                    raise
                logger.warning("worker %s: consumer group missing (Redis reset?); recreating", self.consumer)
                self._group_ready = False
        logger.info("worker %s stopped after %s messages", self.consumer, handled)
        return handled

    def _interruptible_sleep(self, seconds: float) -> None:
        """Sleep, but wake up promptly if a stop (Ctrl+C) is requested."""
        end = time.monotonic() + seconds
        while not self._stop:
            remaining = end - time.monotonic()
            if remaining <= 0:
                break
            time.sleep(min(0.5, remaining))

    # --- reading --------------------------------------------------------------
    def _read_new(self) -> int:
        # 1) Strict priority: peek at each lane in order, without waiting.
        for stream in self.streams:
            response = self.redis.xreadgroup(
                self.group, self.consumer, {stream: ">"}, count=self.batch_size
            )
            if response:
                return self._handle_response(response)
        # 2) Every lane is empty: wait for work to arrive on any of them.
        response = self.redis.xreadgroup(
            self.group, self.consumer, {stream: ">" for stream in self.streams},
            count=self.batch_size, block=self.block_ms,
        )
        return self._handle_response(response) if response else 0

    def _handle_response(self, response) -> int:
        handled = 0
        for stream, messages in response:
            for message_id, fields in messages:
                self._handle_message(stream, message_id, fields)
                handled += 1
                if self._stop:
                    return handled  # the rest stay pending and get reclaimed by others
        return handled

    def _reclaim_stale(self) -> int:
        """Take over messages whose owner has been silent longer than the visibility timeout."""
        handled = 0
        for stream in self.streams:
            result = self.redis.xautoclaim(
                stream, self.group, self.consumer,
                min_idle_time=self.claim_idle_ms, start_id="0-0", count=self.batch_size,
            )
            for message_id, fields in result[1]:
                self._handle_message(stream, message_id, fields)
                handled += 1
        return handled

    def _handle_message(self, stream, message_id, fields) -> None:
        job_id = (fields or {}).get("job_id")
        try:
            outcome = self.process_delivery(job_id)
        except Exception:
            # e.g. database briefly unavailable: leave pending, it will be redelivered
            WORKER_ERRORS.inc()
            logger.exception("worker %s: error handling message %s", self.consumer, message_id)
            return
        if outcome is Outcome.ACK:
            # ACK clears the pending entry; XDEL removes the message itself so the stream
            # does not grow forever. Only acknowledged messages are ever deleted.
            pipe = self.redis.pipeline()
            pipe.xack(stream, self.group, message_id)
            pipe.xdel(stream, message_id)
            pipe.execute()

    # --- the interesting part: one delivery -------------------------------------
    def process_delivery(self, job_id) -> Outcome:
        try:
            job_uuid = uuid.UUID(str(job_id))
        except ValueError:
            logger.warning("dropping message with invalid job id %r", job_id)
            return Outcome.ACK

        # 1. Claim the job (row lock makes this safe against concurrent workers).
        with transaction.atomic():
            job = Job.objects.select_for_update().filter(pk=job_uuid).first()
            if job is None:
                logger.warning("job %s not found; dropping message", job_uuid)
                return Outcome.ACK
            if job.status == Job.Status.RUNNING:
                if job.locked_until is not None and job.locked_until <= timezone.now():
                    # The previous owner never reported back: presume it crashed.
                    job.fail("Lease expired: worker presumed crashed")
                    JOBS_PROCESSED.labels(
                        job_type=self._label(job.job_type), outcome="lease_expired"
                    ).inc()
                    logger.warning("job %s: lease expired, attempt %s failed", job.pk, job.attempts)
                    return Outcome.ACK  # the relay re-queues it after backoff
                return Outcome.KEEP  # someone is legitimately working on it
            if job.status != Job.Status.QUEUED:
                return Outcome.ACK  # duplicate delivery of a finished/failed job
            job.start(self.consumer)
            job_type, payload = job.job_type, job.payload
            wait = max(0.0, (job.started_at - job.run_at).total_seconds())

        JOB_QUEUE_WAIT.observe(wait)

        # 2. Run the handler outside any DB transaction (it may take a while).
        logger.info("job %s (%s): attempt %s started", job_uuid, job_type, job.attempts)
        label = self._label(job_type)
        error = None
        result = None
        WORKER_BUSY.set(1)
        started = time.perf_counter()
        try:
            handler = self.handlers.get(job_type)
            if handler is None:
                raise LookupError(f"No handler registered for job type {job_type!r}")
            result = handler(payload)
        except Exception as exc:
            error = f"{type(exc).__name__}: {exc}"
        finally:
            JOB_DURATION.labels(job_type=label).observe(time.perf_counter() - started)
            WORKER_BUSY.set(0)

        if error is None:
            self._record_success(job_uuid, label, result)
        else:
            self._record_failure(job_uuid, label, error)
        return Outcome.ACK

    def _label(self, job_type: str) -> str:
        """Metric label for a job type. Unknown types share one label to keep cardinality bounded."""
        return job_type if job_type in self.handlers else "unknown"

    # --- recording the outcome, only while we still own the lease -----------------
    def _record_success(self, job_id, label, result) -> None:
        def apply(job):
            try:
                json.dumps(result)
            except (TypeError, ValueError):
                job.fail("Handler returned a result that is not JSON-serialisable")
                return
            job.succeed(result)

        job = self._finalize(job_id, label, apply)
        if job is not None and job.status == Job.Status.SUCCEEDED:
            logger.info("job %s: succeeded", job_id)

    def _record_failure(self, job_id, label, error: str) -> None:
        job = self._finalize(job_id, label, lambda job: job.fail(error))
        if job is not None:
            logger.warning("job %s: attempt failed (%s)", job_id, error)

    def _finalize(self, job_id, label, apply):
        """Apply the outcome if we still hold the lease. Returns the job, or None if we lost it."""
        with transaction.atomic():
            job = Job.objects.select_for_update().get(pk=job_id)
            if job.status != Job.Status.RUNNING or job.locked_by != self.consumer:
                logger.warning(
                    "job %s: lease lost (status=%s owner=%s); discarding our result",
                    job_id, job.status, job.locked_by,
                )
                JOBS_PROCESSED.labels(job_type=label, outcome="lease_lost").inc()
                return None
            apply(job)
        JOBS_PROCESSED.labels(job_type=label, outcome=job.status).inc()
        return job
