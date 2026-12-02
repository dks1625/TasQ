import random
import uuid
from datetime import timedelta

from django.conf import settings
from django.db import models
from django.db.models import F, Q
from django.utils import timezone

from .backoff import compute_backoff_seconds


class InvalidTransition(Exception):
    """Raised when a job is asked to make a state change the state machine forbids."""


class Job(models.Model):
    """A unit of background work and its full lifecycle.

    State machine (enforced in code, see ALLOWED_TRANSITIONS):

        queued -> running -> succeeded
                     |  \\-> failed -> queued   (retry after backoff)
                     \\----> dead -> queued    (retries exhausted; manual retry)

    Methods that change state must be called on a row locked with
    ``select_for_update()`` inside a transaction (see jobs.services).
    """

    class Status(models.TextChoices):
        QUEUED = "queued", "Queued"
        RUNNING = "running", "Running"
        SUCCEEDED = "succeeded", "Succeeded"
        FAILED = "failed", "Failed (retry scheduled)"
        DEAD = "dead", "Dead (retries exhausted)"

    class Priority(models.IntegerChoices):
        LOW = 0, "Low"
        NORMAL = 5, "Normal"
        HIGH = 10, "High"

    ALLOWED_TRANSITIONS = {
        Status.QUEUED: {Status.RUNNING},
        Status.RUNNING: {Status.SUCCEEDED, Status.FAILED, Status.DEAD},
        Status.FAILED: {Status.QUEUED},
        Status.SUCCEEDED: set(),
        Status.DEAD: {Status.QUEUED},  # manual retry only (see retry_dead)
    }

    _STATE_FIELDS = [
        "status", "attempts", "run_at", "locked_by", "locked_until", "result",
        "error", "enqueued_at", "started_at", "finished_at", "updated_at",
    ]

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    client_id = models.CharField(max_length=36, null=True, blank=True, db_index=True)
    job_type = models.CharField(max_length=100, db_index=True)
    payload = models.JSONField(default=dict)

    status = models.CharField(max_length=16, choices=Status.choices, default=Status.QUEUED)
    priority = models.IntegerField(choices=Priority.choices, default=Priority.NORMAL)
    attempts = models.PositiveIntegerField(default=0)
    max_attempts = models.PositiveSmallIntegerField(default=3)

    # Earliest time the job may run (delayed jobs, and retry backoff).
    run_at = models.DateTimeField(default=timezone.now)
    # Set once the job id has been pushed to the broker. NULL + queued + due means
    # "still needs publishing" - the scheduler uses this as a transactional outbox.
    enqueued_at = models.DateTimeField(null=True, blank=True)

    # Lease: a running job is owned by one worker until locked_until passes.
    locked_by = models.CharField(max_length=100, blank=True)
    locked_until = models.DateTimeField(null=True, blank=True)

    result = models.JSONField(null=True, blank=True)
    error = models.TextField(blank=True)

    idempotency_key = models.CharField(max_length=255, null=True, blank=True)
    request_hash = models.CharField(max_length=64, blank=True)

    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)
    started_at = models.DateTimeField(null=True, blank=True)
    finished_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        ordering = ["-created_at"]
        indexes = [
            # Workers/scheduler look for due work: status + run_at, highest priority first.
            models.Index(fields=["status", "run_at", "-priority"], name="job_dequeue_idx"),
            # Tiny partial index: only jobs that still need to be published.
            models.Index(
                fields=["run_at"],
                condition=Q(status="queued", enqueued_at__isnull=True),
                name="job_unpublished_idx",
            ),
        ]
        constraints = [
            models.UniqueConstraint(
                fields=["client_id", "idempotency_key"],
                condition=Q(idempotency_key__isnull=False),
                name="uniq_client_job_idempotency_key",
            ),
            models.CheckConstraint(
                condition=Q(attempts__lte=F("max_attempts")),
                name="job_attempts_lte_max_attempts",
            ),
        ]

    def __str__(self):
        return f"{self.job_type}:{self.pk} [{self.status}]"

    # --- state machine --------------------------------------------------------
    @property
    def has_attempts_left(self) -> bool:
        return self.attempts < self.max_attempts

    def can_transition_to(self, new_status) -> bool:
        current = self.Status(self.status)
        return self.Status(new_status) in self.ALLOWED_TRANSITIONS[current]

    def _move_to(self, new_status) -> None:
        new_status = self.Status(new_status)
        if not self.can_transition_to(new_status):
            raise InvalidTransition(
                f"Job {self.pk}: {self.status} -> {new_status.value} is not allowed"
            )
        self.status = new_status.value

    def _save_state(self) -> None:
        self.save(update_fields=self._STATE_FIELDS)

    def start(self, worker_id: str, *, visibility_timeout=None, now=None) -> None:
        """A worker claims the job: queued -> running, takes a lease."""
        now = now or timezone.now()
        timeout = (
            visibility_timeout
            if visibility_timeout is not None
            else settings.JOB_VISIBILITY_TIMEOUT_SECONDS
        )
        self._move_to(self.Status.RUNNING)
        self.attempts += 1
        self.locked_by = worker_id
        self.locked_until = now + timedelta(seconds=timeout)
        self.started_at = now
        self._save_state()

    def succeed(self, result=None, *, now=None) -> None:
        now = now or timezone.now()
        self._move_to(self.Status.SUCCEEDED)
        self.result = result
        self.error = ""
        self.locked_by = ""
        self.locked_until = None
        self.finished_at = now
        self._save_state()

    def fail(self, error: str, *, now=None, rng=random.random) -> None:
        """Record a failed attempt: schedule a retry, or give up (dead)."""
        now = now or timezone.now()
        if self.has_attempts_left:
            self._move_to(self.Status.FAILED)
            delay = compute_backoff_seconds(
                self.attempts,
                base=settings.JOB_BACKOFF_BASE_SECONDS,
                cap=settings.JOB_BACKOFF_CAP_SECONDS,
                rng=rng,
            )
            self.run_at = now + timedelta(seconds=delay)
        else:
            self._move_to(self.Status.DEAD)
            self.finished_at = now
        self.error = error
        self.locked_by = ""
        self.locked_until = None
        self._save_state()

    def requeue(self) -> None:
        """Retry is due: failed -> queued, and mark it as needing publication again."""
        self._move_to(self.Status.QUEUED)
        self.enqueued_at = None
        self._save_state()

    def retry_dead(self, *, now=None) -> None:
        """Operator action: give a dead job a completely fresh set of attempts."""
        now = now or timezone.now()
        self._move_to(self.Status.QUEUED)
        self.attempts = 0  # the DB forbids attempts > max_attempts, so start over
        self.run_at = now
        self.enqueued_at = None
        self.finished_at = None
        self.locked_by = ""
        self.locked_until = None
        self._save_state()


class Client(models.Model):
    """An API consumer. The raw API key is never stored, only its SHA-256 hash."""
    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    name = models.CharField(max_length=120, unique=True)
    api_key_hash = models.CharField(max_length=64, unique=True)
    rate_limit_per_minute = models.PositiveIntegerField(default=60)
    is_active = models.BooleanField(default=True)
    created_at = models.DateTimeField(auto_now_add=True)

    @property
    def is_authenticated(self):
        return True

    def __str__(self):
        return self.name
