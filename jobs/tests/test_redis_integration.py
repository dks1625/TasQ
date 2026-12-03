"""End-to-end tests against an in-memory fake Redis (pip install -r requirements-dev.txt)."""
import unittest

from django.conf import settings
from django.test import TestCase

from jobs.models import Job
from jobs.redis_queue import RedisStreamPublisher, stream_for_lane
from jobs.worker import Worker

try:
    import fakeredis
except ImportError:  # dev dependency only
    fakeredis = None


@unittest.skipIf(fakeredis is None, "fakeredis not installed (requirements-dev.txt)")
class RedisPipelineTests(TestCase):
    def setUp(self):
        self.redis = fakeredis.FakeRedis(decode_responses=True)

    def pending_count(self, stream):
        return self.redis.xpending(stream, settings.JOB_CONSUMER_GROUP)["pending"]

    def publish(self, job, priority=5):
        RedisStreamPublisher(client=self.redis).publish(str(job.pk), priority=priority)

    def test_publisher_uses_one_stream_per_priority_lane(self):
        job = Job.objects.create(job_type="t")
        self.publish(job, priority=10)
        self.assertEqual(self.redis.xlen(stream_for_lane("high")), 1)
        self.assertEqual(self.redis.xlen(stream_for_lane("normal")), 0)
        self.assertEqual(self.redis.xlen(stream_for_lane("low")), 0)

    def test_publish_consume_and_ack(self):
        job = Job.objects.create(job_type="t")
        self.publish(job)

        worker = Worker(self.redis, consumer="w1", handlers={"t": lambda p: {"ok": True}}, block_ms=10)
        worker.run(max_jobs=1)

        job.refresh_from_db()
        self.assertEqual(job.status, Job.Status.SUCCEEDED)
        stream = stream_for_lane("normal")
        self.assertEqual(self.pending_count(stream), 0)
        self.assertEqual(self.redis.xlen(stream), 0)  # acked messages are deleted

    def test_higher_priority_lanes_are_served_first(self):
        order = []
        handlers = {"t": lambda p: order.append(p["name"]) or {}}
        for name, priority in [("low", 0), ("normal", 5), ("high", 10)]:  # submitted lowest first
            job = Job.objects.create(job_type="t", payload={"name": name}, priority=priority)
            self.publish(job, priority=priority)

        Worker(self.redis, consumer="w1", handlers=handlers, block_ms=10).run(max_jobs=3)

        self.assertEqual(order, ["high", "normal", "low"])

    def test_message_of_a_crashed_worker_is_reclaimed(self):
        job = Job.objects.create(job_type="t", max_attempts=3)
        self.publish(job)
        stream = stream_for_lane("normal")

        # worker "dead" reads the message and claims the job, then vanishes without acking
        self.redis.xgroup_create(stream, settings.JOB_CONSUMER_GROUP, id="0", mkstream=True)
        self.redis.xreadgroup(settings.JOB_CONSUMER_GROUP, "dead", {stream: ">"}, count=1)
        job.start("dead", visibility_timeout=-1)
        self.assertEqual(self.pending_count(stream), 1)

        survivor = Worker(
            self.redis, consumer="survivor", handlers={"t": lambda p: {}},
            block_ms=10, claim_idle_ms=0,
        )
        survivor.run(max_jobs=1)

        job.refresh_from_db()
        self.assertEqual(job.status, Job.Status.FAILED)  # attempt failed; relay will retry it
        self.assertIn("Lease expired", job.error)
        self.assertEqual(self.pending_count(stream), 0)
        self.assertEqual(self.redis.xlen(stream), 0)
