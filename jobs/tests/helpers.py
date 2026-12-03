class RecordingPublisher:
    """Test double: remembers what would have been sent to the broker."""

    published = []

    def publish(self, job_id, *, priority):
        type(self).published.append((job_id, priority))


class FailingPublisher:
    """Test double: simulates the broker being down."""

    def publish(self, job_id, *, priority):
        raise ConnectionError("broker down")


class BrokenLimiter:
    """Test double: a rate limiter whose backend is unreachable."""

    def check(self, key, **kwargs):
        raise ConnectionError("limiter backend down")
