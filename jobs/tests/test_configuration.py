from django.conf import settings
from django.test import SimpleTestCase


class RuntimeConfigurationTests(SimpleTestCase):
    def test_postgresql_is_the_only_configured_database(self):
        self.assertEqual(
            settings.DATABASES["default"]["ENGINE"],
            "django.db.backends.postgresql",
        )

    def test_redis_streams_is_the_default_publisher(self):
        self.assertEqual(
            settings.JOB_PUBLISHER,
            "jobs.redis_queue.RedisStreamPublisher",
        )
