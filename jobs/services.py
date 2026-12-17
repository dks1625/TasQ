"""Business logic, kept out of the views so it can be reused by workers and the scheduler."""
import hashlib
import json
import logging
from dataclasses import dataclass
from datetime import timedelta
from functools import partial

from django.conf import settings
from django.db import IntegrityError, transaction
from django.db.models import Count, Q
from django.utils import timezone

from .models import Job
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


def _replayed_job(idempotency_key: str, request_hash: str):
    existing = Job.objects.filter(idempotency_key=idempotency_key).first()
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
        existing = _replayed_job(idempotency_key, request_hash)
        if existing is not None:
            return CreateResult(existing, created=False)

    try:
        with transaction.atomic():
            job = Job.objects.create(
                job_type=job_type,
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
        existing = _replayed_job(idempotency_key, request_hash)  # lost a race
        if existing is None:
            raise
        return CreateResult(existing, created=False)

    return CreateResult(job, created=True)


def publish_if_due(job_id, *, stale_before=None) -> bool:
    """Publish a due queued job if it is unpublished or its prior delivery is stale.

    The row lock serializes concurrent relay sweeps. A crash after XADD but before
    saving enqueued_at can still produce a duplicate, so delivery is at-least-once.
    """
    now = timezone.now()
    eligible_delivery = Q(enqueued_at__isnull=True)
    if stale_before is not None:
        eligible_delivery |= Q(enqueued_at__lte=stale_before)

    with transaction.atomic():
        due = (
            Job.objects.select_for_update()
            .filter(
                pk=job_id,
                status=Job.Status.QUEUED,
                run_at__lte=now,
            )
            .filter(eligible_delivery)
            .first()
        )
        if due is None:
            return False
        try:
            get_publisher().publish(str(due.pk), priority=int(due.priority))
        except Exception:
            logger.exception("Could not publish job %s; relay will retry", job_id)
            return False
        due.enqueued_at = timezone.now()
        due.save(update_fields=["enqueued_at", "updated_at"])
        return True


def status_counts() -> dict:
    counts = {s.value: 0 for s in Job.Status}
    for row in Job.objects.values("status").annotate(n=Count("id")):
        counts[row["status"]] = row["n"]
    return counts


def relay_due_jobs(*, limit: int = 100) -> tuple:
    """Run one DB-to-Redis reconciliation sweep; return (recovered_or_promoted, published).

    Expired RUNNING leases are failed even if their Redis entry disappeared. Due
    failures are requeued. Queued jobs are republished if their last delivery is
    older than JOB_REPUBLISH_TIMEOUT_SECONDS, covering lost stream entries.
    """
    now = timezone.now()
    recovered = 0

    with transaction.atomic():
        expired_running = list(
            Job.objects.select_for_update(skip_locked=True)
            .filter(
                status=Job.Status.RUNNING,
                locked_until__isnull=False,
                locked_until__lte=now,
            )
            .order_by("locked_until")[:limit]
        )
        for job in expired_running:
            job.fail("Lease expired: worker presumed crashed", now=now)
        recovered = len(expired_running)

    with transaction.atomic():
        failed_due = list(
            Job.objects.select_for_update(skip_locked=True)
            .filter(status=Job.Status.FAILED, run_at__lte=now)
            .order_by("run_at")[: max(0, limit - recovered)]
        )
        for job in failed_due:
            job.requeue()

    stale_before = now - timedelta(
        seconds=settings.JOB_REPUBLISH_TIMEOUT_SECONDS
    )
    to_publish = list(
        Job.objects.filter(
            status=Job.Status.QUEUED,
            run_at__lte=now,
        )
        .filter(Q(enqueued_at__isnull=True) | Q(enqueued_at__lte=stale_before))
        .order_by("-priority", "run_at")
        .values_list("pk", flat=True)[:limit]
    )
    published = sum(
        1 for pk in to_publish if publish_if_due(pk, stale_before=stale_before)
    )
    return recovered + len(failed_due), published
