from django.core.management.base import BaseCommand, CommandError
from django.db import IntegrityError

from jobs.models import Client


class Command(BaseCommand):
    help = "Create an API client and print its key. The key is shown once and cannot be recovered."

    def add_arguments(self, parser):
        parser.add_argument("name")
        parser.add_argument("--rate", type=int, default=60, help="Sustained requests per minute")
        parser.add_argument("--burst", type=int, default=20, help="Burst size")

    def handle(self, *args, **options):
        try:
            client, raw_key = Client.create_with_key(
                options["name"], rate_per_minute=options["rate"], burst=options["burst"]
            )
        except IntegrityError:
            raise CommandError(f"A client named {options['name']!r} already exists.")
        self.stdout.write(self.style.SUCCESS(f"Created client {client.name!r}"))
        self.stdout.write(f"API key (save it now, it is not stored): {raw_key}")
