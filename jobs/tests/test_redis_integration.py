"""End-to-end tests against an in-memory fake Redis (pip install -r requirements-dev.txt)."""
import unittest

from django.conf import settings
from django.test import TestCase

from redis.exceptions import ConnectionError as RedisConnectionError
from redis.exceptions import ResponseError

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


class FlakyRedis:
    """Proxy around a real (fake) Redis whose first `failures` calls raise `error`."""

    def __init__(self, real, failures, error=None):
        self._real = real
        self.failures = failures
        self._error = error or (lambda: RedisConnectionError("Redis is down"))

    def __getattr__(self, name):
        attr = getattr(self._real, name)
        if not callable(attr):
            return attr

        def call(*args, **kwargs):
            if self.failures > 0:
                self.failures -= 1
                raise self._error()
            return attr(*args, **kwargs)

        return call


@unittest.skipIf(fakeredis is None, "fakeredis not installed (requirements-dev.txt)")
class RedisOutageTests(TestCase):
    def setUp(self):
        self.real = fakeredis.FakeRedis(decode_responses=True)
        self.job = Job.objects.create(job_type="t")
        RedisStreamPublisher(client=self.real).publish(str(self.job.pk), priority=5)

    def make_worker(self, redis_client, **kwargs):
        return Worker(
            redis_client, consumer="w1", handlers={"t": lambda p: {"ok": True}}, block_ms=10, **kwargs
        )

    def test_worker_waits_with_growing_delays_then_carries_on(self):
        waits = []
        worker = self.make_worker(FlakyRedis(self.real, failures=3), sleep=waits.append)

        worker.run(max_jobs=1)

        self.assertEqual(waits, [1.0, 2.0, 4.0])
        self.job.refresh_from_db()
        self.assertEqual(self.job.status, Job.Status.SUCCEEDED)

    def test_wait_never_exceeds_the_maximum(self):
        waits = []
        worker = self.make_worker(FlakyRedis(self.real, failures=8), sleep=waits.append)

        worker.run(max_jobs=1)

        self.assertEqual(max(waits), Worker.RECONNECT_MAX)

    def test_worker_can_still_be_stopped_while_redis_is_down(self):
        worker = self.make_worker(FlakyRedis(self.real, failures=10**6))
        worker._sleep = lambda seconds: worker.stop()  # "Ctrl+C" during the first wait

        self.assertEqual(worker.run(), 0)  # returns instead of hanging

    def test_worker_recreates_a_consumer_group_that_redis_lost(self):
        error = lambda: ResponseError("NOGROUP No such key or consumer group")
        worker = self.make_worker(FlakyRedis(self.real, failures=1, error=error))
        worker._group_ready = True  # pretend the group existed before Redis was reset

        worker.run(max_jobs=1)

        self.job.refresh_from_db()
        self.assertEqual(self.job.status, Job.Status.SUCCEEDED)
