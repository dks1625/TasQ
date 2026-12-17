from datetime import timedelta

from django.test import TestCase, override_settings
from django.utils import timezone

from jobs.models import Job
from jobs.services import relay_due_jobs
from jobs.tests.helpers import FailingPublisher, RecordingPublisher


@override_settings(
    JOB_PUBLISHER="jobs.tests.helpers.RecordingPublisher",
    JOB_BACKOFF_BASE_SECONDS=2,
    JOB_BACKOFF_CAP_SECONDS=300,
    JOB_REPUBLISH_TIMEOUT_SECONDS=120,
)
class RelayTests(TestCase):
    def setUp(self):
        RecordingPublisher.published.clear()

    def failed_job(self, rng):
        job = Job.objects.create(job_type="t", max_attempts=3)
        job.start("w1")
        job.fail("boom", rng=rng)
        return job

    def test_due_failed_job_is_requeued_and_published(self):
        job = self.failed_job(rng=lambda: 0.0)
        promoted, published = relay_due_jobs()
        self.assertEqual((promoted, published), (1, 1))
        job.refresh_from_db()
        self.assertEqual(job.status, Job.Status.QUEUED)
        self.assertIsNotNone(job.enqueued_at)
        self.assertEqual(RecordingPublisher.published, [(str(job.pk), 5)])

    def test_failed_job_still_in_backoff_is_left_alone(self):
        job = self.failed_job(rng=lambda: 1.0)
        promoted, published = relay_due_jobs()
        self.assertEqual((promoted, published), (0, 0))
        job.refresh_from_db()
        self.assertEqual(job.status, Job.Status.FAILED)

    def test_unpublished_queued_jobs_are_published_highest_priority_first(self):
        low = Job.objects.create(job_type="t", priority=Job.Priority.LOW)
        high = Job.objects.create(job_type="t", priority=Job.Priority.HIGH)
        relay_due_jobs()
        self.assertEqual(
            [job_id for job_id, _ in RecordingPublisher.published],
            [str(high.pk), str(low.pk)],
        )

    def test_delayed_and_recently_published_jobs_are_skipped(self):
        Job.objects.create(job_type="t", run_at=timezone.now() + timedelta(hours=1))
        Job.objects.create(job_type="t", enqueued_at=timezone.now())
        self.assertEqual(relay_due_jobs(), (0, 0))
        self.assertEqual(RecordingPublisher.published, [])

    def test_broker_failure_leaves_job_unpublished_for_next_sweep(self):
        job = Job.objects.create(job_type="t")
        with override_settings(JOB_PUBLISHER="jobs.tests.helpers.FailingPublisher"):
            self.assertEqual(relay_due_jobs(), (0, 0))
        job.refresh_from_db()
        self.assertIsNone(job.enqueued_at)

        with override_settings(JOB_PUBLISHER="jobs.tests.helpers.RecordingPublisher"):
            self.assertEqual(relay_due_jobs(), (0, 1))
        job.refresh_from_db()
        self.assertIsNotNone(job.enqueued_at)

    def test_stale_published_job_is_republished(self):
        old_delivery = timezone.now() - timedelta(seconds=121)
        job = Job.objects.create(job_type="t", enqueued_at=old_delivery)
        promoted, published = relay_due_jobs()
        self.assertEqual((promoted, published), (0, 1))
        job.refresh_from_db()
        self.assertGreater(job.enqueued_at, old_delivery)
        self.assertEqual(RecordingPublisher.published, [(str(job.pk), 5)])

    def test_relay_recovers_expired_running_job_without_redis_message(self):
        job = Job.objects.create(job_type="t", max_attempts=3)
        job.start("crashed-worker", visibility_timeout=-1)
        promoted, published = relay_due_jobs()
        self.assertEqual(promoted, 1)
        self.assertEqual(published, 0)
        job.refresh_from_db()
        self.assertEqual(job.status, Job.Status.FAILED)
        self.assertIn("Lease expired", job.error)
        self.assertEqual(job.locked_by, "")
        self.assertIsNone(job.locked_until)

    def test_expired_last_attempt_becomes_dead(self):
        job = Job.objects.create(job_type="t", max_attempts=1)
        job.start("crashed-worker", visibility_timeout=-1)
        relay_due_jobs()
        job.refresh_from_db()
        self.assertEqual(job.status, Job.Status.DEAD)

    def test_relay_is_idempotent_until_delivery_becomes_stale(self):
        Job.objects.create(job_type="t")
        self.assertEqual(relay_due_jobs(), (0, 1))
        self.assertEqual(relay_due_jobs(), (0, 0))
