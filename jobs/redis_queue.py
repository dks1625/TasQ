"""Redis Streams implementation of the broker interface (see jobs/queue.py).

Why Streams (not a plain list or pub/sub)? A stream with a *consumer group* gives
at-least-once delivery for free: a message stays in the group's Pending Entries
List until a worker explicitly XACKs it, so a worker crash cannot lose a job.
"""
from functools import lru_cache

import redis
from django.conf import settings


@lru_cache(maxsize=1)
def get_redis() -> redis.Redis:
    """Shared client for the web process. Short timeouts so a Redis outage cannot hang requests."""
    return redis.Redis.from_url(
        settings.REDIS_URL,
        decode_responses=True,
        socket_connect_timeout=2,
        socket_timeout=5,
    )


class RedisStreamPublisher:
    def __init__(self, client=None):
        self.client = client or get_redis()

    def publish(self, job_id: str, *, priority: int) -> None:
        # Only the id travels through the broker; Postgres stays the source of truth.
        stream = (settings.JOB_STREAM_HIGH if priority >= 10 else settings.JOB_STREAM_LOW if priority <= 0 else settings.JOB_STREAM)\n        self.client.xadd(stream, {"job_id": job_id, "priority": priority})
