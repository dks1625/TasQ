import hashlib

from django.core.cache import cache
from django.test import TestCase, override_settings
from django.urls import reverse
from rest_framework.test import APIClient

from jobs.models import Client, Job


@override_settings(JOB_PUBLISHER="jobs.tests.helpers.RecordingPublisher")
class ClientApiTests(TestCase):
    def setUp(self):
        cache.clear()
        self.raw_key = "test-client-secret"
        self.client_record = Client.objects.create(
            name="test-client",
            api_key_hash=hashlib.sha256(self.raw_key.encode()).hexdigest(),
            rate_limit_per_minute=2,
        )
        self.api = APIClient()
        self.url = reverse("job-list")

    def auth(self):
        self.api.credentials(HTTP_X_API_KEY=self.raw_key)

    def test_missing_and_invalid_keys_are_rejected(self):
        self.assertEqual(self.api.post(self.url, {"job_type": "demo"}, format="json").status_code, 401)
        self.api.credentials(HTTP_X_API_KEY="wrong")
        self.assertEqual(self.api.post(self.url, {"job_type": "demo"}, format="json").status_code, 401)

    def test_jobs_are_owned_and_isolated_by_client(self):
        other = Client.objects.create(name="other", api_key_hash="b" * 64)
        self.auth()
        response = self.api.post(self.url, {"job_type": "demo"}, format="json")
        self.assertEqual(response.status_code, 201)
        job = Job.objects.get(pk=response.data["id"])
        self.assertEqual(job.client_id, str(self.client_record.pk))

        self.api.credentials(HTTP_X_API_KEY="other")
        other.api_key_hash = hashlib.sha256(b"other").hexdigest()
        other.save()
        self.api.credentials(HTTP_X_API_KEY="other")
        self.assertEqual(self.api.get(reverse("job-detail", args=[job.pk])).status_code, 404)

    def test_per_client_rate_limit_returns_429(self):
        self.auth()
        self.assertEqual(self.api.get(self.url).status_code, 200)
        self.assertEqual(self.api.get(self.url).status_code, 200)
        self.assertEqual(self.api.get(self.url).status_code, 429)
