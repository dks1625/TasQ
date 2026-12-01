"""Retry backoff: exponential growth with full jitter.

Pure function (no Django imports) so it is trivial to unit test. Full jitter
spreads retries out so that a burst of failures does not come back as a burst
of retries (the "thundering herd" problem).
"""
import random
from typing import Callable


def compute_backoff_seconds(
    attempt: int,
    *,
    base: float,
    cap: float,
    rng: Callable[[], float] = random.random,
) -> float:
    """Return how long to wait before retrying after `attempt` failed (1-based)."""
    if attempt < 1:
        raise ValueError("attempt must be >= 1")
    ceiling = min(cap, base * (2 ** (attempt - 1)))
    return rng() * ceiling
