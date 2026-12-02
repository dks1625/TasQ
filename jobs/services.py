"""Business logic, kept out of the views so it can be reused by workers and the scheduler."""
import hashlib
import json
import logging
from dataclasses import dataclass
from datetime import timedelta
from functools import partial

from django.conf import settings
from django.db import IntegrityError, transaction
from django.db.models import Count
from django.utils import timezone

from .models import InvalidTransition, Job
from .queue import get_publisher

logger = logging.getLogger(__name__)


class IdempotencyConflict(Exception):
    """Same Idempotency-Key was reused with a different request body."""


@dataclass(frozen=True)
class CreateResult:
    job: Job
    created: bool


def compute_request_hash(*, job_type, payload, priority, max_attempts) -> str:
    canonical = json.dumps(
        {
            "job_type": job_type,
            "payload": payload,
            "priority": int(priority),
            "max_attempts": max_attempts,
        },
        sort_keys=True,
        separators=(",", ":"),
    )
    return hashlib.sha256(canonical.encode()).hexdigest()


def _replayed_job(idempotency_key: str, request_hash: str, client_id=None):
    existing = Job.objects.filter(idempotency_key=idempotency_key, client_id=client_id).first()
    if existing is None:
        return None
    if existing.request_hash != request_hash:
        raise IdempotencyConflict(idempotency_key)
    return existing


def create_job(
    *,
    job_type,
    payload=None,
    priority=Job.Priority.NORMAL,
    max_attempts=None,
    run_at=None,
    idempotency_key=None,
    client_id=None,
) -> CreateResult:
    """Create a job exactly once per idempotency key.

    Safe under retries and races: the unique constraint on idempotency_key is the
    final arbiter, so two concurrent identical requests produce one job.
    """
    payload = payload if payload is not None else {}
    max_attempts = max_attempts or settings.JOB_DEFAULT_MAX_ATTEMPTS
    run_at = run_at or timezone.now()
    request_hash = compute_request_hash(
        job_type=job_type, payload=payload, priority=priority, max_attempts=max_attempts
    )

    if idempotency_key:
        existing = _replayed_job(idempotency_key, request_hash, client_id)
        if existing is not None:
            return CreateResult(existing, created=False)

    try:
        with transaction.atomic():
            job = Job.objects.create(
                job_type=job_type,
                client_id=client_id,
                payload=payload,
                priority=priority,
                max_attempts=max_attempts,
                run_at=run_at,
                idempotency_key=idempotency_key or None,
                request_hash=request_hash,
            )
            # Publish only after the row is durably committed.
            transaction.on_commit(partial(publish_if_due, job.pk))
    except IntegrityError:
        if not idempotency_key:
            raise
        existing = _replayed_job(idempotency_key, request_hash, client_id)  # lost a race
        if existing is None:
            raise
        return CreateResult(existing, created=False)

    return CreateResult(job, created=True)


def publish_if_due(job_id) -> bool:
    """Push a queued, due, unpublished job to the broker. Never raises.

    If the broker is down the job simply stays `enqueued_at IS NULL`, and the
    scheduler (next milestone) will publish it later. A job can occasionally be
    published twice (at-least-once); workers guard against that because only a
    `queued` job can transition to `running`.
    """
    due = Job.objects.filter(
        pk=job_id,
        status=Job.Status.QUEUED,
        enqueued_at__isnull=True,
        run_at__lte=timezone.now(),
    ).first()
    if due is None:
        return False
    try:
        get_publisher().publish(str(due.pk), priority=int(due.priority))
    except Exception:
        logger.exception("Could not publish job %s; scheduler will retry", job_id)
        return False
    Job.objects.filter(pk=job_id, enqueued_at__isnull=True).update(enqueued_at=timezone.now())
    return True


def status_counts(*, client_id=None) -> dict:
    counts = {s.value: 0 for s in Job.Status}
    qs = Job.objects.all()
    if client_id is not None:
        qs = qs.filter(client_id=client_id)
    for row in qs.values("status").annotate(n=Count("id")):
        counts[row["status"]] = row["n"]
    return counts


def relay_due_jobs(*, limit: int = 100, republish_after=None) -> tuple:
    """One relay sweep. Returns (promoted, published).

    1. failed jobs whose backoff has elapsed go back to `queued` (retry);
    2. every due `queued` job that has not reached the broker yet is published.

    Step 2 is what makes broker outages and crashed-before-publish requests safe:
    the database row is the durable record, publishing is retried until it works.
    A job may occasionally be published twice (at-least-once); workers tolerate that.
    """
    now = timezone.now()

    if republish_after is not None:
        _reset_stale_published(now, republish_after, limit)

    with transaction.atomic():
        failed_due = list(
            Job.objects.select_for_update(skip_locked=True)
            .filter(status=Job.Status.FAILED, run_at__lte=now)
            .order_by("run_at")[:limit]
        )
        for job in failed_due:
            job.requeue()

    to_publish = list(
        Job.objects.filter(
            status=Job.Status.QUEUED, enqueued_at__isnull=True, run_at__lte=now
        )
        .order_by("-priority", "run_at")
        .values_list("pk", flat=True)[:limit]
    )
    published = sum(1 for pk in to_publish if publish_if_due(pk))
    return len(failed_due), published


def _reset_stale_published(now, older_than_seconds, limit) -> int:
    """Forget that long-waiting queued jobs were published, so they get published again.

    Covers the case where Redis lost the message (restart, flush, eviction). Publishing
    twice is safe: only one delivery can move a job from `queued` to `running`.
    """
    cutoff = now - timedelta(seconds=older_than_seconds)
    stale_ids = list(
        Job.objects.filter(status=Job.Status.QUEUED, enqueued_at__lt=cutoff, run_at__lte=now)
        .values_list("pk", flat=True)[:limit]
    )
    if not stale_ids:
        return 0
    reset = Job.objects.filter(
        pk__in=stale_ids, status=Job.Status.QUEUED, enqueued_at__lt=cutoff
    ).update(enqueued_at=None)
    if reset:
        logger.warning("republishing %s job(s) still queued after %ss", reset, older_than_seconds)
    return reset


class JobNotRetryable(Exception):
    """Only dead jobs can be retried by hand."""


def retry_job(job_id) -> Job:
    """Give a dead job a fresh set of attempts and send it back to the queue."""
    with transaction.atomic():
        job = Job.objects.select_for_update().get(pk=job_id)
        try:
            job.retry_dead()
        except InvalidTransition as exc:
            raise JobNotRetryable(str(exc)) from exc
        transaction.on_commit(partial(publish_if_due, job.pk))
    return job
