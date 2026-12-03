from unittest import mock

from django.test import TestCase, override_settings
from django.urls import reverse
from rest_framework.test import APITestCase

from jobs.models import Client, Job
from jobs.ratelimit import reset_limiters
from jobs.tests.helpers import BrokenLimiter, RecordingPublisher

BODY = {"job_type": "demo.echo", "payload": {"n": 1}}
COMMON = dict(JOB_PUBLISHER="jobs.tests.helpers.RecordingPublisher")


class ClientModelTests(TestCase):
    def test_only_a_hash_of_the_key_is_stored(self):
        client, raw_key = Client.create_with_key("acme")
        self.assertTrue(raw_key.startswith("tq_"))
        self.assertTrue(raw_key.startswith(client.key_prefix))
        self.assertEqual(client.key_hash, Client.hash_key(raw_key))
        self.assertNotIn(raw_key, (client.key_hash, client.key_prefix))


class ApiHelpers:
    def post(self, body=BODY, key=None, **extra):
        if key:
            extra["HTTP_X_API_KEY"] = key
        return self.client.post(reverse("job-list"), body, format="json", **extra)

    def get(self, url, key=None):
        extra = {"HTTP_X_API_KEY": key} if key else {}
        return self.client.get(url, **extra)


@override_settings(JOB_API_KEY_REQUIRED=True, RATE_LIMIT_BACKEND="off", **COMMON)
class ApiKeyAuthTests(ApiHelpers, APITestCase):
    def setUp(self):
        RecordingPublisher.published.clear()
        self.acme, self.acme_key = Client.create_with_key("acme")
        self.globex, self.globex_key = Client.create_with_key("globex")

    def test_requests_without_a_key_are_rejected(self):
        self.assertEqual(self.get(reverse("job-list")).status_code, 401)
        self.assertEqual(self.post().status_code, 401)

    def test_unknown_key_is_rejected(self):
        self.assertEqual(self.post(key="tq_not_a_real_key").status_code, 401)

    def test_inactive_client_is_rejected(self):
        Client.objects.filter(pk=self.acme.pk).update(is_active=False)
        self.assertEqual(self.post(key=self.acme_key).status_code, 401)

    def test_valid_key_can_create_and_list(self):
        self.assertEqual(self.post(key=self.acme_key).status_code, 201)
        listing = self.get(reverse("job-list"), key=self.acme_key)
        self.assertEqual(listing.status_code, 200)
        self.assertEqual(listing.data["count"], 1)
        self.assertEqual(Job.objects.get().client, self.acme)

    def test_clients_only_see_their_own_jobs(self):
        job_id = self.post(key=self.acme_key).data["id"]

        other = self.get(reverse("job-detail", args=[job_id]), key=self.globex_key)
        self.assertEqual(other.status_code, 404)
        self.assertEqual(self.get(reverse("job-list"), key=self.globex_key).data["count"], 0)
        self.assertEqual(self.get(reverse("job-stats"), key=self.globex_key).data["total"], 0)

        own = self.get(reverse("job-detail", args=[job_id]), key=self.acme_key)
        self.assertEqual(own.status_code, 200)
        self.assertEqual(self.get(reverse("job-stats"), key=self.acme_key).data["total"], 1)

    def test_idempotency_keys_are_scoped_per_client(self):
        first = self.post(key=self.acme_key, HTTP_IDEMPOTENCY_KEY="order-1")
        second = self.post(key=self.globex_key, HTTP_IDEMPOTENCY_KEY="order-1")
        replay = self.post(key=self.acme_key, HTTP_IDEMPOTENCY_KEY="order-1")

        self.assertEqual((first.status_code, second.status_code), (201, 201))
        self.assertNotEqual(first.data["id"], second.data["id"])
        self.assertEqual(replay.status_code, 200)
        self.assertEqual(replay.data["id"], first.data["id"])
        self.assertEqual(Job.objects.count(), 2)

    def test_health_check_stays_open(self):
        self.assertEqual(self.client.get(reverse("healthz")).status_code, 200)


@override_settings(RATE_LIMIT_BACKEND="memory", **COMMON)
class RateLimitTests(ApiHelpers, APITestCase):
    def setUp(self):
        reset_limiters()
        RecordingPublisher.published.clear()

    def test_client_is_limited_after_its_burst_and_others_are_unaffected(self):
        _, slow_key = Client.create_with_key("slow", rate_per_minute=1, burst=2)
        _, other_key = Client.create_with_key("other", rate_per_minute=1, burst=2)

        self.assertEqual(self.post(key=slow_key).status_code, 201)
        self.assertEqual(self.post(key=slow_key).status_code, 201)
        blocked = self.post(key=slow_key)

        self.assertEqual(blocked.status_code, 429)
        self.assertIn("Retry-After", blocked)
        self.assertEqual(self.post(key=other_key).status_code, 201)

    @override_settings(RATE_LIMIT_ANON_BURST=1, RATE_LIMIT_ANON_PER_MINUTE=1)
    def test_callers_without_a_key_are_limited_by_ip(self):
        self.assertEqual(self.post().status_code, 201)
        self.assertEqual(self.post().status_code, 429)

    def test_reads_are_not_rate_limited(self):
        _, key = Client.create_with_key("reader", rate_per_minute=1, burst=1)
        for _ in range(5):
            self.assertEqual(self.get(reverse("job-list"), key=key).status_code, 200)

    def test_a_broken_limiter_fails_open(self):
        with mock.patch("jobs.throttling.get_limiter", return_value=BrokenLimiter()):
            self.assertEqual(self.post().status_code, 201)
