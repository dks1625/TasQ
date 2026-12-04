import signal
import socket
from datetime import timedelta
from unittest import mock

from django.core.management import call_command
from django.test import SimpleTestCase, TestCase, override_settings
from django.urls import reverse
from django.utils import timezone
from rest_framework.test import APITestCase

from jobs.metrics import (
    API_REGISTRY, RELAY_REGISTRY, WORKER_REGISTRY, start_metrics_server,
)
from jobs.models import Job
from jobs.ratelimit import reset_limiters
from jobs.tests.helpers import RecordingPublisher
from jobs.worker import Worker

try:
    import fakeredis
except ImportError:
    fakeredis = None


import unittest

unittest_skip_no_fakeredis = unittest.skipIf(fakeredis is None, "fakeredis not installed (requirements-dev.txt)")


def value(registry, name, **labels):
    return registry.get_sample_value(name, labels) or 0.0


def total(registry, name):
    return sum(s.value for family in registry.collect() for s in family.samples if s.name == name)


@mock.patch("jobs.metrics.get_redis", side_effect=ConnectionError("down"))
class QueueStateCollectorTests(TestCase):
    def gauge(self, name, **labels):
        return value(API_REGISTRY, name, **labels)

    def test_jobs_are_counted_by_status(self, _redis):
        Job.objects.create(job_type="t")
        Job.objects.create(job_type="t")
        done = Job.objects.create(job_type="t")
        done.start("w1")
        done.succeed({})

        self.assertEqual(self.gauge("taskqueue_jobs", status="queued"), 2)
        self.assertEqual(self.gauge("taskqueue_jobs", status="succeeded"), 1)
        self.assertEqual(self.gauge("taskqueue_jobs", status="dead"), 0)

    def test_oldest_due_job_age(self, _redis):
        self.assertEqual(self.gauge("taskqueue_oldest_due_job_age_seconds"), 0)
        Job.objects.create(job_type="t", run_at=timezone.now() - timedelta(seconds=30))
        Job.objects.create(job_type="t", run_at=timezone.now() + timedelta(hours=1))  # not due
        self.assertGreaterEqual(self.gauge("taskqueue_oldest_due_job_age_seconds"), 29)

    def test_unpublished_jobs_are_counted(self, _redis):
        Job.objects.create(job_type="t")
        Job.objects.create(job_type="t")
        Job.objects.create(job_type="t", enqueued_at=timezone.now())
        Job.objects.create(job_type="t", run_at=timezone.now() + timedelta(hours=1))
        self.assertEqual(self.gauge("taskqueue_jobs_unpublished"), 2)

    def test_redis_outage_is_reported_not_raised(self, _redis):
        self.assertEqual(self.gauge("taskqueue_redis_up"), 0)

    @unittest_skip_no_fakeredis
    def test_stream_depth_per_lane(self, redis_mock):
        fake = fakeredis.FakeRedis(decode_responses=True)
        redis_mock.side_effect = None
        redis_mock.return_value = fake
        fake.xadd("taskqueue:jobs:high", {"job_id": "x"})

        self.assertEqual(self.gauge("taskqueue_redis_up"), 1)
        self.assertEqual(self.gauge("taskqueue_stream_length", lane="high"), 1)
        self.assertEqual(self.gauge("taskqueue_stream_length", lane="low"), 0)


@mock.patch("jobs.metrics.get_redis", side_effect=ConnectionError("down"))
class MetricsEndpointTests(TestCase):
    def test_endpoint_serves_prometheus_text(self, _redis):
        Job.objects.create(job_type="t")
        resp = self.client.get(reverse("metrics"))
        self.assertEqual(resp.status_code, 200)
        self.assertTrue(resp["Content-Type"].startswith("text/plain"))
        self.assertIn('taskqueue_jobs{status="queued"} 1.0', resp.content.decode())

    @override_settings(METRICS_ENABLED=False)
    def test_endpoint_can_be_disabled(self, _redis):
        self.assertEqual(self.client.get(reverse("metrics")).status_code, 404)

    def test_scraping_does_not_count_as_api_traffic(self, _redis):
        before = total(API_REGISTRY, "taskqueue_http_requests_total")
        self.client.get(reverse("metrics"))
        self.assertEqual(total(API_REGISTRY, "taskqueue_http_requests_total"), before)

    def test_ordinary_requests_are_counted_and_timed(self, _redis):
        before = total(API_REGISTRY, "taskqueue_http_requests_total")
        timed_before = total(API_REGISTRY, "taskqueue_http_request_duration_seconds_count")
        self.client.get(reverse("job-list"))
        self.assertEqual(total(API_REGISTRY, "taskqueue_http_requests_total") - before, 1)
        self.assertEqual(
            total(API_REGISTRY, "taskqueue_http_request_duration_seconds_count") - timed_before, 1
        )


@override_settings(JOB_PUBLISHER="jobs.tests.helpers.RecordingPublisher", RATE_LIMIT_BACKEND="off")
class SubmissionMetricsTests(APITestCase):
    def setUp(self):
        RecordingPublisher.published.clear()

    def submitted(self, result):
        return value(API_REGISTRY, "taskqueue_jobs_submitted_total", result=result)

    def post(self, body, key):
        return self.client.post(reverse("job-list"), body, format="json", HTTP_IDEMPOTENCY_KEY=key)

    def test_created_replayed_and_conflicting_submissions_are_counted(self):
        created, replayed, conflict = (self.submitted(r) for r in ("created", "replayed", "conflict"))

        self.post({"job_type": "t", "payload": {"n": 1}}, "k1")
        self.post({"job_type": "t", "payload": {"n": 1}}, "k1")
        self.post({"job_type": "t", "payload": {"n": 2}}, "k1")

        self.assertEqual(self.submitted("created") - created, 1)
        self.assertEqual(self.submitted("replayed") - replayed, 1)
        self.assertEqual(self.submitted("conflict") - conflict, 1)


@override_settings(
    JOB_PUBLISHER="jobs.tests.helpers.RecordingPublisher", RATE_LIMIT_BACKEND="memory",
    RATE_LIMIT_ANON_BURST=1, RATE_LIMIT_ANON_PER_MINUTE=1,
)
class RateLimitMetricsTests(APITestCase):
    def setUp(self):
        reset_limiters()

    def test_rejections_are_counted(self):
        before = value(API_REGISTRY, "taskqueue_rate_limited_total", caller="anon")
        self.client.post(reverse("job-list"), {"job_type": "t"}, format="json")
        second = self.client.post(reverse("job-list"), {"job_type": "t"}, format="json")
        self.assertEqual(second.status_code, 429)
        self.assertEqual(value(API_REGISTRY, "taskqueue_rate_limited_total", caller="anon") - before, 1)


class WorkerMetricsTests(TestCase):
    def processed(self, outcome, job_type="t"):
        return value(WORKER_REGISTRY, "taskqueue_jobs_processed_total", job_type=job_type, outcome=outcome)

    def run_one(self, handler, **job_kwargs):
        job = Job.objects.create(job_type="t", **job_kwargs)
        Worker(None, consumer="w1", handlers={"t": handler}).process_delivery(str(job.pk))
        return job

    def test_success_is_counted_and_timed(self):
        done = self.processed("succeeded")
        durations = value(WORKER_REGISTRY, "taskqueue_job_duration_seconds_count", job_type="t")
        waits = value(WORKER_REGISTRY, "taskqueue_job_queue_wait_seconds_count")

        self.run_one(lambda p: {"ok": True})

        self.assertEqual(self.processed("succeeded") - done, 1)
        self.assertEqual(value(WORKER_REGISTRY, "taskqueue_job_duration_seconds_count", job_type="t") - durations, 1)
        self.assertEqual(value(WORKER_REGISTRY, "taskqueue_job_queue_wait_seconds_count") - waits, 1)

    def test_failed_then_dead_attempts_are_counted(self):
        failed, dead = self.processed("failed"), self.processed("dead")

        def boom(payload):
            raise RuntimeError("x")

        self.run_one(boom, max_attempts=3)
        self.run_one(boom, max_attempts=1)

        self.assertEqual(self.processed("failed") - failed, 1)
        self.assertEqual(self.processed("dead") - dead, 1)

    def test_unknown_job_types_share_one_label(self):
        before = self.processed("failed", job_type="unknown")
        job = Job.objects.create(job_type="made-up-by-a-client")
        Worker(None, consumer="w1", handlers={}).process_delivery(str(job.pk))
        self.assertEqual(self.processed("failed", job_type="unknown") - before, 1)
        self.assertEqual(self.processed("failed", job_type="made-up-by-a-client"), 0)

    def test_expired_lease_is_counted(self):
        before = self.processed("lease_expired")
        job = Job.objects.create(job_type="t")
        job.start("crashed", visibility_timeout=-1)
        Worker(None, consumer="w1", handlers={"t": lambda p: {}}).process_delivery(str(job.pk))
        self.assertEqual(self.processed("lease_expired") - before, 1)

    def test_lost_lease_is_counted(self):
        before = self.processed("lease_lost")
        job = Job.objects.create(job_type="t")

        def slow(payload):
            Job.objects.filter(pk=job.pk).update(locked_by="intruder")
            return {}

        Worker(None, consumer="w1", handlers={"t": slow}).process_delivery(str(job.pk))
        self.assertEqual(self.processed("lease_lost") - before, 1)


@override_settings(JOB_PUBLISHER="jobs.tests.helpers.RecordingPublisher")
class RelayMetricsTests(TestCase):
    def test_a_sweep_updates_the_counters(self):
        RecordingPublisher.published.clear()
        Job.objects.create(job_type="t")
        sweeps = value(RELAY_REGISTRY, "taskqueue_relay_sweeps_total", result="swept")
        published = value(RELAY_REGISTRY, "taskqueue_relay_published_total")

        saved = {sig: signal.getsignal(sig) for sig in (signal.SIGINT, signal.SIGTERM)}
        try:
            call_command("run_relay", "--once", "--metrics-port", "0")
        finally:
            for sig, handler in saved.items():
                signal.signal(sig, handler)

        self.assertEqual(value(RELAY_REGISTRY, "taskqueue_relay_sweeps_total", result="swept") - sweeps, 1)
        self.assertEqual(value(RELAY_REGISTRY, "taskqueue_relay_published_total") - published, 1)


class MetricsServerTests(SimpleTestCase):
    def test_gives_up_when_every_port_is_taken(self):
        with socket.socket() as blocker:
            blocker.bind(("0.0.0.0", 0))
            busy_port = blocker.getsockname()[1]
            self.assertIsNone(start_metrics_server(WORKER_REGISTRY, busy_port, attempts=1))
