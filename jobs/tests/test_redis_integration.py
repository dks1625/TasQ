"""End-to-end tests against an in-memory fake Redis (pip install -r requirements-dev.txt)."""
import unittest

from django.conf import settings
from django.test import TestCase

from jobs.models import Job
from jobs.redis_queue import RedisStreamPublisher
from jobs.worker import Worker

try:
    import fakeredis
except ImportError:  # dev dependency only
    fakeredis = None


@unittest.skipIf(fakeredis is None, "fakeredis not installed (requirements-dev.txt)")
class RedisPipelineTests(TestCase):
    def setUp(self):
        self.redis = fakeredis.FakeRedis(decode_responses=True)

    def pending_count(self):
        return self.redis.xpending(settings.JOB_STREAM, settings.JOB_CONSUMER_GROUP)["pending"]

    def test_publish_consume_and_ack(self):
        job = Job.objects.create(job_type="t")
        RedisStreamPublisher(client=self.redis).publish(str(job.pk), priority=5)

        worker = Worker(self.redis, consumer="w1", handlers={"t": lambda p: {"ok": True}}, block_ms=10)
        worker.run(max_jobs=1)

        job.refresh_from_db()
        self.assertEqual(job.status, Job.Status.SUCCEEDED)
        self.assertEqual(self.pending_count(), 0)
        self.assertEqual(self.redis.xlen(settings.JOB_STREAM), 0)  # acked messages are deleted

    def test_message_of_a_crashed_worker_is_reclaimed(self):
        job = Job.objects.create(job_type="t", max_attempts=3)
        RedisStreamPublisher(client=self.redis).publish(str(job.pk), priority=5)

        # worker "dead" reads the message and claims the job, then vanishes without acking
        self.redis.xgroup_create(settings.JOB_STREAM, settings.JOB_CONSUMER_GROUP, id="0", mkstream=True)
        self.redis.xreadgroup(settings.JOB_CONSUMER_GROUP, "dead", {settings.JOB_STREAM: ">"}, count=1)
        job.start("dead", visibility_timeout=-1)
        self.assertEqual(self.pending_count(), 1)

        survivor = Worker(
            self.redis, consumer="survivor", handlers={"t": lambda p: {}},
            block_ms=10, claim_idle_ms=0,
        )
        survivor.run(max_jobs=1)

        job.refresh_from_db()
        self.assertEqual(job.status, Job.Status.FAILED)  # attempt failed; relay will retry it
        self.assertIn("Lease expired", job.error)
        self.assertEqual(self.pending_count(), 0)
        self.assertEqual(self.redis.xlen(settings.JOB_STREAM), 0)  # acked messages are deleted
