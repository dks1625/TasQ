import signal
import time

from django.conf import settings
from django.core.management.base import BaseCommand

from jobs.locking import single_sweeper
from jobs.metrics import (
    RELAY_PROMOTED, RELAY_PUBLISHED, RELAY_REGISTRY, RELAY_SWEEPS, start_metrics_server,
)
from jobs.services import relay_due_jobs


class Command(BaseCommand):
    help = (
        "Relay loop: promote failed jobs whose backoff elapsed, publish queued jobs that "
        "have not reached the broker, and republish jobs the broker seems to have lost. "
        "Safe to run several copies: only one sweeps at a time (Postgres advisory lock)."
    )

    def add_arguments(self, parser):
        parser.add_argument("--interval", type=float, default=1.0, help="Seconds between sweeps")
        parser.add_argument("--once", action="store_true", help="Run a single sweep and exit")
        parser.add_argument(
            "--metrics-port", type=int, default=9201,
            help="Prometheus port (0 disables; the next free port is used if this one is busy)",
        )
        parser.add_argument(
            "--republish-after", type=int, default=settings.JOB_REPUBLISH_AFTER_SECONDS,
            help="Republish jobs still queued this many seconds after publishing",
        )

    def handle(self, *args, **options):
        stop = False

        def _stop(signum, frame):
            nonlocal stop
            stop = True

        signal.signal(signal.SIGINT, _stop)
        signal.signal(signal.SIGTERM, _stop)

        if options["metrics_port"]:
            port = start_metrics_server(RELAY_REGISTRY, options["metrics_port"])
            if port:
                self.stdout.write(f"Metrics on http://localhost:{port}/metrics")
        self.stdout.write(self.style.SUCCESS("Relay started."))
        while not stop:
            with single_sweeper() as is_sweeper:
                if is_sweeper:
                    promoted, published = relay_due_jobs(republish_after=options["republish_after"])
                    RELAY_SWEEPS.labels(result="swept").inc()
                    RELAY_PROMOTED.inc(promoted)
                    RELAY_PUBLISHED.inc(published)
                    if promoted or published:
                        self.stdout.write(f"promoted={promoted} published={published}")
                else:
                    RELAY_SWEEPS.labels(result="skipped").inc()
            if options["once"]:
                break
            time.sleep(options["interval"])
