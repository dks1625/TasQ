import os
import socket

import redis
from django.conf import settings
from django.core.management.base import BaseCommand

from jobs.handlers import HANDLERS
from jobs.metrics import WORKER_REGISTRY, start_metrics_server
from jobs.worker import Worker


class Command(BaseCommand):
    help = "Run one queue worker process. Start several terminals to scale out."

    def add_arguments(self, parser):
        parser.add_argument("--name", help="Consumer name (default: <host>-<pid>)")
        parser.add_argument("--batch-size", type=int, default=1)
        parser.add_argument("--block-ms", type=int, default=2000)
        parser.add_argument("--max-jobs", type=int, default=None, help="Exit after N messages")
        parser.add_argument(
            "--metrics-port", type=int, default=9101,
            help="Prometheus port (0 disables; the next free port is used if this one is busy)",
        )

    def handle(self, *args, **options):
        client = redis.Redis.from_url(
            settings.REDIS_URL, decode_responses=True, socket_timeout=15, socket_connect_timeout=5
        )
        name = options["name"] or f"{socket.gethostname()}-{os.getpid()}"
        worker = Worker(
            client,
            consumer=name,
            handlers=HANDLERS,
            batch_size=options["batch_size"],
            block_ms=options["block_ms"],
        )
        worker.install_signal_handlers()
        if options["metrics_port"]:
            port = start_metrics_server(WORKER_REGISTRY, options["metrics_port"])
            if port:
                self.stdout.write(f"Metrics on http://localhost:{port}/metrics")
            else:
                self.stderr.write("No free metrics port; continuing without metrics.")
        self.stdout.write(self.style.SUCCESS(f"Worker {name} started. Handlers: {sorted(HANDLERS)}"))
        worker.run(max_jobs=options["max_jobs"])
