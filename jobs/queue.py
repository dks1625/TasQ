"""Broker abstraction.

The application uses Redis Streams by default. LoggingPublisher remains available
only as an explicit diagnostic/test implementation; it is never selected by the
TasQ runtime settings.
"""
import logging
from typing import Protocol

from django.conf import settings
from django.utils.module_loading import import_string

logger = logging.getLogger(__name__)


class JobPublisher(Protocol):
    def publish(self, job_id: str, *, priority: int) -> None: ...


class LoggingPublisher:
    """Diagnostic publisher that logs instead of delivering to Redis."""

    def publish(self, job_id: str, *, priority: int) -> None:
        logger.info("publish job_id=%s priority=%s", job_id, priority)


def get_publisher() -> JobPublisher:
    return import_string(settings.JOB_PUBLISHER)()
