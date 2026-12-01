"""Broker abstraction.

The API only knows about this tiny interface. The Redis Streams implementation
is the next milestone; until then jobs are just logged, so the Django part can
be built and tested in isolation.
"""
import logging
from typing import Protocol

from django.conf import settings
from django.utils.module_loading import import_string

logger = logging.getLogger(__name__)


class JobPublisher(Protocol):
    def publish(self, job_id: str, *, priority: int) -> None: ...


class LoggingPublisher:
    """Default publisher: no broker, just logs. Safe for local development."""

    def publish(self, job_id: str, *, priority: int) -> None:
        logger.info("publish job_id=%s priority=%s", job_id, priority)


def get_publisher() -> JobPublisher:
    return import_string(settings.JOB_PUBLISHER)()
