"""Create an API client and print its one-time API key."""
import hashlib
import secrets

from django.core.management.base import BaseCommand, CommandError

from jobs.models import Client


class Command(BaseCommand):
    help = "Create a TasQ API client. The generated API key is shown only once."

    def add_arguments(self, parser):
        parser.add_argument("name")
        parser.add_argument("--rate-limit", type=int, default=60, help="Requests per minute")

    def handle(self, *args, **options):
        name = options["name"].strip()
        limit = options["rate_limit"]
        if not name or limit < 1:
            raise CommandError("Provide a client name and a positive --rate-limit.")
        raw_key = secrets.token_urlsafe(32)
        client = Client.objects.create(
            name=name,
            api_key_hash=hashlib.sha256(raw_key.encode("utf-8")).hexdigest(),
            rate_limit_per_minute=limit,
        )
        self.stdout.write(self.style.SUCCESS(f"Created client {client.name} ({client.pk})"))
        self.stdout.write("Save this API key now; it cannot be retrieved later:")
        self.stdout.write(raw_key)
