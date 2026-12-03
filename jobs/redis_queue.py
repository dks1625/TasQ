"""Redis Streams implementation of the broker interface (see jobs/queue.py).

Why Streams (not a plain list or pub/sub)? A stream with a *consumer group* gives
at-least-once delivery for free: a message stays in the group's Pending Entries
List until a worker explicitly XACKs it, so a worker crash cannot lose a job.

Priority lanes: there is one stream per lane (high / normal / low). Workers always
look at `high` first, then `normal`, then `low`.
"""
from functools import lru_cache

import redis
from django.conf import settings

LANES = ("high", "normal", "low")  # highest priority first


def lane_for_priority(priority: int) -> str:
    if priority >= 10:
        return "high"
    if priority >= 5:
        return "normal"
    return "low"


def stream_for_lane(lane: str) -> str:
    return f"{settings.JOB_STREAM}:{lane}"


def stream_for_priority(priority: int) -> str:
    return stream_for_lane(lane_for_priority(priority))


def all_streams() -> list:
    return [stream_for_lane(lane) for lane in LANES]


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
        self.client.xadd(stream_for_priority(priority), {"job_id": job_id, "priority": priority})
