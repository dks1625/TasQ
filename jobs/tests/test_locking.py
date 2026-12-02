from django.test import TestCase

from jobs.locking import single_sweeper


class SingleSweeperTests(TestCase):
    def test_a_lone_relay_may_always_sweep(self):
        # SQLite: nothing to coordinate. PostgreSQL: the lock is free, and re-entrant
        # within one session. Either way a lone process gets permission every time.
        for _ in range(3):
            with single_sweeper() as may_sweep:
                self.assertIs(may_sweep, True)
