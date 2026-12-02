from datetime import timedelta

from django.test import TestCase, override_settings
from django.utils import timezone

from jobs.models import Job
from jobs.services import relay_due_jobs
from jobs.tests.helpers import RecordingPublisher


@override_settings(
    JOB_PUBLISHER="jobs.tests.helpers.RecordingPublisher",
    JOB_BACKOFF_BASE_SECONDS=2,
    JOB_BACKOFF_CAP_SECONDS=300,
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
        job = self.failed_job(rng=lambda: 0.0)  # zero delay: due immediately

        promoted, published = relay_due_jobs()

        self.assertEqual((promoted, published), (1, 1))
        job.refresh_from_db()
        self.assertEqual(job.status, Job.Status.QUEUED)
        self.assertIsNotNone(job.enqueued_at)
        self.assertEqual(RecordingPublisher.published, [(str(job.pk), 5)])

    def test_failed_job_still_in_backoff_is_left_alone(self):
        job = self.failed_job(rng=lambda: 1.0)  # waits the full 2 seconds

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

    def test_delayed_and_already_published_jobs_are_skipped(self):
        Job.objects.create(job_type="t", run_at=timezone.now() + timedelta(hours=1))
        Job.objects.create(job_type="t", enqueued_at=timezone.now())

        self.assertEqual(relay_due_jobs(), (0, 0))
        self.assertEqual(RecordingPublisher.published, [])

    def test_relay_is_idempotent(self):
        Job.objects.create(job_type="t")
        self.assertEqual(relay_due_jobs(), (0, 1))
        self.assertEqual(relay_due_jobs(), (0, 0))

    def test_stale_published_jobs_are_republished_only_when_asked(self):
        stale = Job.objects.create(
            job_type="t", enqueued_at=timezone.now() - timedelta(minutes=10)
        )
        fresh = Job.objects.create(job_type="t", enqueued_at=timezone.now())

        self.assertEqual(relay_due_jobs(), (0, 0))  # feature is off by default
        self.assertEqual(relay_due_jobs(republish_after=300), (0, 1))

        self.assertEqual(RecordingPublisher.published, [(str(stale.pk), 5)])
        fresh.refresh_from_db()
        self.assertIsNotNone(fresh.enqueued_at)
