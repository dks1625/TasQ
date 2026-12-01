import uuid

from django.test import TestCase
from django.utils import timezone

from jobs.models import Job
from jobs.worker import Outcome, Worker


def make_worker(handlers=None):
    # process_delivery() only touches the database, so no Redis client is needed here.
    return Worker(None, consumer="worker-1", handlers=handlers or {})


class ProcessDeliveryTests(TestCase):
    def make_job(self, **kwargs):
        return Job.objects.create(job_type="t", payload={"n": 2}, **kwargs)

    def test_success_records_the_result(self):
        job = self.make_job()
        worker = make_worker({"t": lambda p: {"doubled": p["n"] * 2}})

        self.assertEqual(worker.process_delivery(str(job.pk)), Outcome.ACK)

        job.refresh_from_db()
        self.assertEqual(job.status, Job.Status.SUCCEEDED)
        self.assertEqual(job.result, {"doubled": 4})
        self.assertEqual(job.attempts, 1)

    def test_handler_exception_schedules_a_retry(self):
        job = self.make_job(max_attempts=3)

        def boom(payload):
            raise ValueError("bad input")

        self.assertEqual(make_worker({"t": boom}).process_delivery(str(job.pk)), Outcome.ACK)

        job.refresh_from_db()
        self.assertEqual(job.status, Job.Status.FAILED)
        self.assertIn("ValueError: bad input", job.error)

    def test_exhausted_retries_end_in_dead(self):
        job = self.make_job(max_attempts=1)

        def boom(payload):
            raise RuntimeError("nope")

        make_worker({"t": boom}).process_delivery(str(job.pk))

        job.refresh_from_db()
        self.assertEqual(job.status, Job.Status.DEAD)

    def test_unknown_job_type_fails_the_attempt(self):
        job = self.make_job()
        make_worker({}).process_delivery(str(job.pk))
        job.refresh_from_db()
        self.assertEqual(job.status, Job.Status.FAILED)
        self.assertIn("No handler registered", job.error)

    def test_non_json_result_fails_the_attempt(self):
        job = self.make_job()
        make_worker({"t": lambda p: object()}).process_delivery(str(job.pk))
        job.refresh_from_db()
        self.assertEqual(job.status, Job.Status.FAILED)

    def test_duplicate_delivery_of_a_finished_job_is_ignored(self):
        job = self.make_job()
        job.start("someone")
        job.succeed({"done": True})

        def must_not_run(payload):
            raise AssertionError("handler ran twice")

        outcome = make_worker({"t": must_not_run}).process_delivery(str(job.pk))

        self.assertEqual(outcome, Outcome.ACK)
        job.refresh_from_db()
        self.assertEqual(job.status, Job.Status.SUCCEEDED)
        self.assertEqual(job.result, {"done": True})

    def test_unknown_and_malformed_ids_are_dropped(self):
        worker = make_worker()
        self.assertEqual(worker.process_delivery(str(uuid.uuid4())), Outcome.ACK)
        self.assertEqual(worker.process_delivery("garbage"), Outcome.ACK)
        self.assertEqual(worker.process_delivery(None), Outcome.ACK)

    def test_live_lease_leaves_the_message_pending(self):
        job = self.make_job()
        job.start("other-worker", visibility_timeout=60)

        outcome = make_worker({"t": lambda p: {}}).process_delivery(str(job.pk))

        self.assertEqual(outcome, Outcome.KEEP)
        job.refresh_from_db()
        self.assertEqual(job.status, Job.Status.RUNNING)
        self.assertEqual(job.locked_by, "other-worker")

    def test_expired_lease_fails_the_attempt_so_it_can_retry(self):
        job = self.make_job(max_attempts=3)
        job.start("crashed-worker", visibility_timeout=-1)  # lease already in the past

        outcome = make_worker({"t": lambda p: {}}).process_delivery(str(job.pk))

        self.assertEqual(outcome, Outcome.ACK)
        job.refresh_from_db()
        self.assertEqual(job.status, Job.Status.FAILED)
        self.assertIn("Lease expired", job.error)

    def test_expired_lease_on_the_last_attempt_is_dead(self):
        job = self.make_job(max_attempts=1)
        job.start("crashed-worker", visibility_timeout=-1)

        make_worker().process_delivery(str(job.pk))

        job.refresh_from_db()
        self.assertEqual(job.status, Job.Status.DEAD)

    def test_result_is_discarded_if_another_worker_took_over(self):
        job = self.make_job()

        def slow_handler(payload):
            # while we "work", the lease is taken over by someone else
            Job.objects.filter(pk=job.pk).update(locked_by="intruder")
            return {"late": True}

        make_worker({"t": slow_handler}).process_delivery(str(job.pk))

        job.refresh_from_db()
        self.assertEqual(job.status, Job.Status.RUNNING)
        self.assertEqual(job.locked_by, "intruder")
        self.assertIsNone(job.result)
