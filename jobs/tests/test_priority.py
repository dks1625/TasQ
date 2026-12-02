from django.test import TestCase, override_settings

from jobs.models import Job
from jobs.redis_queue import RedisStreamPublisher


class PriorityRoutingTests(TestCase):
    @override_settings(JOB_STREAM="tasq:test", JOB_STREAM_HIGH="tasq:test:high", JOB_STREAM_LOW="tasq:test:low")
    def test_publisher_routes_each_priority_to_its_lane(self):
        class FakeRedis:
            def __init__(self):
                self.calls = []
            def xadd(self, stream, fields):
                self.calls.append((stream, fields))

        fake = FakeRedis()
        publisher = RedisStreamPublisher(client=fake)
        publisher.publish("high-id", priority=10)
        publisher.publish("normal-id", priority=5)
        publisher.publish("low-id", priority=0)

        self.assertEqual([call[0] for call in fake.calls], [
            "tasq:test:high", "tasq:test", "tasq:test:low"
        ])
