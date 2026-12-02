from datetime import timedelta

import hashlib

from django.test import override_settings
from django.urls import reverse
from django.utils import timezone
from rest_framework.test import APITestCase

from jobs.models import Client, Job
from jobs.tests.helpers import RecordingPublisher


@override_settings(JOB_PUBLISHER="jobs.tests.helpers.RecordingPublisher")
class JobCreateApiTests(APITestCase):
    def setUp(self):
        RecordingPublisher.published.clear()
        raw_key = "api-test-key"
        self.api_client = Client.objects.create(name="api-test", api_key_hash=hashlib.sha256(raw_key.encode()).hexdigest())
        self.client.credentials(HTTP_X_API_KEY=raw_key)
        self.list_url = reverse("job-list")

    def post(self, body, key=None):
        extra = {"HTTP_IDEMPOTENCY_KEY": key} if key else {}
        return self.client.post(self.list_url, body, format="json", **extra)

    def test_create_returns_201_and_publishes_after_commit(self):
        with self.captureOnCommitCallbacks(execute=True) as callbacks:
            resp = self.post({"job_type": "send_email", "payload": {"to": "a@b.c"}, "priority": 10})
        self.assertEqual(resp.status_code, 201)
        self.assertEqual(resp.data["status"], "queued")
        self.assertEqual(len(callbacks), 1)
        self.assertEqual(RecordingPublisher.published, [(resp.data["id"], 10)])
        self.assertIsNotNone(Job.objects.get(pk=resp.data["id"]).enqueued_at)

    def test_delayed_job_is_not_published_yet(self):
        run_at = (timezone.now() + timedelta(hours=1)).isoformat()
        with self.captureOnCommitCallbacks(execute=True):
            resp = self.post({"job_type": "report", "run_at": run_at})
        self.assertEqual(resp.status_code, 201)
        self.assertEqual(RecordingPublisher.published, [])
        self.assertIsNone(Job.objects.get(pk=resp.data["id"]).enqueued_at)

    @override_settings(JOB_PUBLISHER="jobs.tests.helpers.FailingPublisher")
    def test_broker_outage_does_not_fail_the_request(self):
        with self.captureOnCommitCallbacks(execute=True):
            resp = self.post({"job_type": "send_email"})
        self.assertEqual(resp.status_code, 201)
        job = Job.objects.get(pk=resp.data["id"])
        self.assertEqual(job.status, Job.Status.QUEUED)
        self.assertIsNone(job.enqueued_at)  # left for the scheduler to pick up

    def test_idempotent_replay_returns_the_original_job(self):
        body = {"job_type": "send_email", "payload": {"n": 1}}
        with self.captureOnCommitCallbacks(execute=True):
            first = self.post(body, key="order-42")
        with self.captureOnCommitCallbacks(execute=True) as callbacks:
            second = self.post(body, key="order-42")
        self.assertEqual(first.status_code, 201)
        self.assertEqual(second.status_code, 200)
        self.assertEqual(second.data["id"], first.data["id"])
        self.assertEqual(second["Idempotent-Replayed"], "true")
        self.assertEqual(Job.objects.count(), 1)
        self.assertEqual(callbacks, [])
        self.assertEqual(len(RecordingPublisher.published), 1)

    def test_same_key_with_different_body_is_a_conflict(self):
        self.post({"job_type": "send_email", "payload": {"n": 1}}, key="order-42")
        resp = self.post({"job_type": "send_email", "payload": {"n": 2}}, key="order-42")
        self.assertEqual(resp.status_code, 409)
        self.assertEqual(Job.objects.count(), 1)

    def test_invalid_requests_are_rejected(self):
        bad_bodies = [
            {},
            {"job_type": "Bad Type!"},
            {"job_type": "x", "priority": 7},
            {"job_type": "x", "max_attempts": 0},
            {"job_type": "x", "payload": [1, 2]},
        ]
        for body in bad_bodies:
            with self.subTest(body=body):
                self.assertEqual(self.post(body).status_code, 400)
        self.assertEqual(Job.objects.count(), 0)


class JobReadApiTests(APITestCase):
    def setUp(self):
        raw_key = "read-test-key"
        self.api_client = Client.objects.create(name="read-test", api_key_hash=hashlib.sha256(raw_key.encode()).hexdigest())
        self.client.credentials(HTTP_X_API_KEY=raw_key)

    def test_retrieve_and_404(self):
        job = Job.objects.create(job_type="demo", client_id=str(self.api_client.pk))
        ok = self.client.get(reverse("job-detail", args=[job.pk]))
        self.assertEqual(ok.status_code, 200)
        self.assertEqual(ok.data["job_type"], "demo")
        missing = self.client.get(reverse("job-detail", args=["not-a-uuid"]))
        self.assertEqual(missing.status_code, 404)

    def test_list_is_paginated_and_filterable(self):
        Job.objects.create(job_type="a", client_id=str(self.api_client.pk))
        Job.objects.create(job_type="b", client_id=str(self.api_client.pk))
        done = Job.objects.create(job_type="a", client_id=str(self.api_client.pk))
        done.start("w1")
        done.succeed({})

        everything = self.client.get(reverse("job-list"))
        self.assertEqual(everything.data["count"], 3)

        queued = self.client.get(reverse("job-list"), {"status": "queued"})
        self.assertEqual(queued.data["count"], 2)

        only_a = self.client.get(reverse("job-list"), {"job_type": "a"})
        self.assertEqual(only_a.data["count"], 2)

        bad = self.client.get(reverse("job-list"), {"status": "nope"})
        self.assertEqual(bad.status_code, 400)

    def test_stats_counts_every_status(self):
        Job.objects.create(job_type="a")
        job = Job.objects.create(job_type="b")
        job.start("w1")
        resp = self.client.get(reverse("job-stats"))
        self.assertEqual(resp.status_code, 200)
        self.assertEqual(resp.data["total"], 2)
        self.assertEqual(
            resp.data["by_status"],
            {"queued": 1, "running": 1, "succeeded": 0, "failed": 0, "dead": 0},
        )

    def test_healthz(self):
        resp = self.client.get(reverse("healthz"))
        self.assertEqual(resp.status_code, 200)
        self.assertEqual(resp.json(), {"status": "ok"})


@override_settings(JOB_PUBLISHER="jobs.tests.helpers.RecordingPublisher")
class JobRetryApiTests(APITestCase):
    def setUp(self):
        RecordingPublisher.published.clear()
        raw_key = "retry-test-key"
        self.api_client = Client.objects.create(name="retry-test", api_key_hash=hashlib.sha256(raw_key.encode()).hexdigest())
        self.client.credentials(HTTP_X_API_KEY=raw_key)

    def dead_job(self):
        job = Job.objects.create(job_type="t", max_attempts=1, client_id=str(self.api_client.pk))
        job.start("w1")
        job.fail("boom")
        return job

    def test_retry_requeues_a_dead_job_and_publishes_it(self):
        job = self.dead_job()
        with self.captureOnCommitCallbacks(execute=True):
            resp = self.client.post(reverse("job-retry", args=[job.pk]))
        self.assertEqual(resp.status_code, 200)
        self.assertEqual(resp.data["status"], "queued")
        self.assertEqual(resp.data["attempts"], 0)
        self.assertEqual(RecordingPublisher.published, [(str(job.pk), 5)])

    def test_only_dead_jobs_can_be_retried(self):
        job = Job.objects.create(job_type="t", client_id=str(self.api_client.pk))
        resp = self.client.post(reverse("job-retry", args=[job.pk]))
        self.assertEqual(resp.status_code, 409)

    def test_unknown_job_is_404(self):
        import uuid

        resp = self.client.post(reverse("job-retry", args=[uuid.uuid4()]))
        self.assertEqual(resp.status_code, 404)
