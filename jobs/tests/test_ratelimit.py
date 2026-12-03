import unittest

from django.test import SimpleTestCase

from jobs.ratelimit import InMemoryTokenBucket, RedisTokenBucket
from jobs.redis_queue import lane_for_priority

try:
    import fakeredis
    import lupa  # noqa: F401  (fakeredis needs it to run Lua scripts)
except ImportError:
    fakeredis = None


class FakeClock:
    def __init__(self):
        self.now = 0.0

    def __call__(self):
        return self.now


class InMemoryTokenBucketTests(SimpleTestCase):
    def setUp(self):
        self.clock = FakeClock()
        self.bucket = InMemoryTokenBucket(clock=self.clock)

    def check(self, key="k", capacity=3, rate=1.0):
        return self.bucket.check(key, capacity=capacity, rate_per_sec=rate)

    def test_burst_up_to_capacity_then_blocked(self):
        self.assertEqual([self.check().allowed for _ in range(4)], [True, True, True, False])

    def test_blocked_call_says_when_to_retry(self):
        for _ in range(3):
            self.check()
        decision = self.check()
        self.assertFalse(decision.allowed)
        self.assertAlmostEqual(decision.retry_after, 1.0)

    def test_tokens_refill_over_time(self):
        for _ in range(3):
            self.check()
        self.clock.now = 2.0  # two tokens have refilled
        self.assertEqual([self.check().allowed for _ in range(3)], [True, True, False])

    def test_bucket_never_holds_more_than_capacity(self):
        self.check()
        self.clock.now = 1000.0
        self.assertEqual([self.check().allowed for _ in range(4)], [True, True, True, False])

    def test_keys_are_independent(self):
        for _ in range(3):
            self.check("a")
        self.assertFalse(self.check("a").allowed)
        self.assertTrue(self.check("b").allowed)


@unittest.skipIf(fakeredis is None, "needs fakeredis[lua] (requirements-dev.txt)")
class RedisTokenBucketTests(SimpleTestCase):
    def setUp(self):
        self.bucket = RedisTokenBucket(fakeredis.FakeRedis(decode_responses=True))

    def check(self):
        return self.bucket.check("k", capacity=3, rate_per_sec=0.001)  # effectively no refill

    def test_burst_then_blocked(self):
        self.assertEqual([self.check().allowed for _ in range(4)], [True, True, True, False])

    def test_blocked_call_says_when_to_retry(self):
        for _ in range(3):
            self.check()
        decision = self.check()
        self.assertFalse(decision.allowed)
        self.assertGreater(decision.retry_after, 0)


class PriorityLaneTests(SimpleTestCase):
    def test_priorities_map_to_lanes(self):
        self.assertEqual(lane_for_priority(10), "high")
        self.assertEqual(lane_for_priority(5), "normal")
        self.assertEqual(lane_for_priority(0), "low")
        self.assertEqual(lane_for_priority(7), "normal")
        self.assertEqual(lane_for_priority(4), "low")
