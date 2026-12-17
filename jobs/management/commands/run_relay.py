import signal
import time

from django.core.management.base import BaseCommand

from jobs.services import relay_due_jobs


class Command(BaseCommand):
    help = (
        "Reconcile queued jobs, recover expired worker leases, promote retries, "
        "and republish jobs whose Redis delivery is stale."
    )

    def add_arguments(self, parser):
        parser.add_argument("--interval", type=float, default=1.0, help="Seconds between sweeps")
        parser.add_argument("--once", action="store_true", help="Run a single sweep and exit")

    def handle(self, *args, **options):
        stop = False

        def _stop(signum, frame):
            nonlocal stop
            stop = True

        signal.signal(signal.SIGINT, _stop)
        signal.signal(signal.SIGTERM, _stop)

        self.stdout.write(self.style.SUCCESS("Relay started."))
        while not stop:
            recovered_or_promoted, published = relay_due_jobs()
            if recovered_or_promoted or published:
                self.stdout.write(
                    f"recovered_or_promoted={recovered_or_promoted} published={published}"
                )
            if options["once"]:
                break
            time.sleep(options["interval"])
