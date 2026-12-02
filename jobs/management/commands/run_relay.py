import signal
import time

from django.conf import settings
from django.core.management.base import BaseCommand

from jobs.locking import single_sweeper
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

        self.stdout.write(self.style.SUCCESS("Relay started."))
        while not stop:
            with single_sweeper() as is_sweeper:
                if is_sweeper:
                    promoted, published = relay_due_jobs(republish_after=options["republish_after"])
                    if promoted or published:
                        self.stdout.write(f"promoted={promoted} published={published}")
            if options["once"]:
                break
            time.sleep(options["interval"])
