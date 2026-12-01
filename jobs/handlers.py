"""Job handlers: plain functions that take the payload dict and return a JSON-serialisable result.

Register one with ``@register("my.job_type")``. The ``demo.*`` handlers exist so the
whole pipeline (success, retries, dead-lettering, crash recovery) can be shown end to end.
"""
import os
import random
import time
from typing import Any, Callable

from django.conf import settings

HANDLERS: dict[str, Callable[[dict], Any]] = {}


def register(job_type: str):
    def decorator(func):
        HANDLERS[job_type] = func
        return func

    return decorator


@register("demo.echo")
def echo(payload: dict):
    return {"echo": payload}


@register("demo.sleep")
def sleep(payload: dict):
    seconds = float(payload.get("seconds", 1))
    time.sleep(seconds)
    return {"slept": seconds}


@register("demo.flaky")
def flaky(payload: dict):
    if random.random() < float(payload.get("failure_rate", 0.5)):
        raise RuntimeError("random failure")
    return {"ok": True}


@register("demo.fail")
def always_fail(payload: dict):
    raise RuntimeError(payload.get("message", "this handler always fails"))


if settings.DEBUG:

    @register("demo.crash")
    def crash(payload: dict):
        """Kill the worker process instantly, like a power cut (used to demo crash recovery)."""
        os._exit(1)

    @register("demo.crash_once")
    def crash_once(payload: dict):
        """Crash the worker on the first run only, then succeed when the job is retried."""
        import tempfile

        marker = os.path.join(tempfile.gettempdir(), f"taskqueue-crash-{payload.get('id', 'default')}")
        if not os.path.exists(marker):
            open(marker, "w").close()
            os._exit(1)
        os.remove(marker)
        return {"recovered": True}
