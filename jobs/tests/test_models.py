from datetime import timedelta

from django.db import IntegrityError, transaction
from django.test import SimpleTestCase, TestCase, override_settings
from django.utils import timezone

from jobs.backoff import compute_backoff_seconds
from jobs.models import InvalidTransition, Job


class BackoffTests(SimpleTestCase):
    def test_grows_exponentially_until_cap(self):
        values = [
            compute_backoff_seconds(n, base=2, cap=30, rng=lambda: 1.0) for n in range(1, 7)
        ]
        self.assertEqual(values, [2, 4, 8, 16, 30, 30])

    def test_jitter_scales_the_delay(self):
        self.assertEqual(compute_backoff_seconds(3, base=2, cap=300, rng=lambda: 0.5), 4.0)
        self.assertEqual(compute_backoff_seconds(3, base=2, cap=300, rng=lambda: 0.0), 0.0)

    def test_attempt_must_be_positive(self):
        with self.assertRaises(ValueError):
            compute_backoff_seconds(0, base=2, cap=30)


@override_settings(JOB_BACKOFF_BASE_SECONDS=2, JOB_BACKOFF_CAP_SECONDS=300)
class JobStateMachineTests(TestCase):
    def make_job(self, **kwargs):
        return Job.objects.create(job_type="demo", **kwargs)

    def test_new_job_defaults(self):
        job = self.make_job()
        self.assertEqual(job.status, Job.Status.QUEUED)
        self.assertEqual(job.attempts, 0)
        self.assertEqual(job.priority, Job.Priority.NORMAL)

    def test_start_marks_running_and_takes_a_lease(self):
        job = self.make_job()
        now = timezone.now()
        job.start("worker-1", visibility_timeout=30, now=now)
        job.refresh_from_db()
        self.assertEqual(job.status, Job.Status.RUNNING)
        self.assertEqual(job.attempts, 1)
        self.assertEqual(job.locked_by, "worker-1")
        self.assertEqual(job.locked_until, now + timedelta(seconds=30))
        self.assertEqual(job.started_at, now)

    def test_succeed_stores_result_and_releases_lease(self):
        job = self.make_job()
        job.start("worker-1")
        job.succeed({"ok": True})
        job.refresh_from_db()
        self.assertEqual(job.status, Job.Status.SUCCEEDED)
        self.assertEqual(job.result, {"ok": True})
        self.assertEqual(job.locked_by, "")
        self.assertIsNone(job.locked_until)
        self.assertIsNotNone(job.finished_at)

    def test_failure_with_attempts_left_schedules_a_retry(self):
        job = self.make_job(max_attempts=3)
        now = timezone.now()
        job.start("worker-1", now=now)
        job.fail("boom", now=now, rng=lambda: 1.0)
        job.refresh_from_db()
        self.assertEqual(job.status, Job.Status.FAILED)
        self.assertEqual(job.error, "boom")
        self.assertEqual(job.run_at, now + timedelta(seconds=2))
        self.assertIsNone(job.finished_at)

    def test_failure_on_last_attempt_is_dead(self):
        job = self.make_job(max_attempts=1)
        job.start("worker-1")
        job.fail("boom")
        job.refresh_from_db()
        self.assertEqual(job.status, Job.Status.DEAD)
        self.assertIsNotNone(job.finished_at)

    def test_requeue_makes_a_failed_job_publishable_again(self):
        job = self.make_job(max_attempts=3)
        job.start("worker-1")
        job.fail("boom")
        job.enqueued_at = timezone.now()
        job.requeue()
        job.refresh_from_db()
        self.assertEqual(job.status, Job.Status.QUEUED)
        self.assertIsNone(job.enqueued_at)

    def test_illegal_transitions_are_rejected(self):
        job = self.make_job()
        with self.assertRaises(InvalidTransition):
            job.succeed({})  # queued -> succeeded is not allowed
        with self.assertRaises(InvalidTransition):
            job.fail("x")  # queued -> failed is not allowed

        job.start("worker-1")
        job.succeed({})
        with self.assertRaises(InvalidTransition):
            job.start("worker-2")  # terminal state

    def test_database_rejects_attempts_above_max(self):
        with self.assertRaises(IntegrityError):
            with transaction.atomic():
                Job.objects.create(job_type="demo", attempts=5, max_attempts=3)

    def test_retry_dead_gives_a_dead_job_a_fresh_start(self):
        job = self.make_job(max_attempts=1)
        job.start("worker-1")
        job.fail("boom")
        self.assertEqual(job.status, Job.Status.DEAD)

        job.retry_dead()

        job.refresh_from_db()
        self.assertEqual(job.status, Job.Status.QUEUED)
        self.assertEqual(job.attempts, 0)
        self.assertIsNone(job.enqueued_at)
        self.assertIsNone(job.finished_at)

    def test_only_dead_jobs_can_be_retried_by_hand(self):
        queued = self.make_job()
        with self.assertRaises(InvalidTransition):
            queued.retry_dead()

        done = self.make_job()
        done.start("worker-1")
        done.succeed({})
        with self.assertRaises(InvalidTransition):
            done.retry_dead()
