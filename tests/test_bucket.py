from concurrent.futures import ThreadPoolExecutor
from threading import Barrier

import pytest

from py_rate_limiter import BucketConfig, TokenBucket


def test_starts_full_and_supports_bulk_permits():
    bucket = TokenBucket(BucketConfig(3, 0))
    assert not bucket.try_acquire(4)
    assert bucket.try_acquire(2)
    assert bucket.try_acquire()
    assert not bucket.try_acquire()


def test_refill_keeps_fractional_tokens_and_caps_at_capacity():
    now = 0
    bucket = TokenBucket(BucketConfig(2, 2), clock_ns=lambda: now)
    assert bucket.try_acquire(2)
    now = 250_000_000
    assert not bucket.try_acquire()
    now = 500_000_000
    assert bucket.try_acquire()
    now = 20_000_000_000
    assert bucket.try_acquire(2)
    assert not bucket.try_acquire()


def test_concurrent_threads_share_a_single_capacity():
    bucket = TokenBucket(BucketConfig(7, 0))
    start = Barrier(24, timeout=5)

    def acquire(_):
        start.wait()
        return bucket.try_acquire()

    with ThreadPoolExecutor(max_workers=24) as pool:
        assert sum(pool.map(acquire, range(24))) == 7


@pytest.mark.parametrize("permits", [True, 0, -1, 1.0])
def test_rejects_invalid_permits(permits):
    with pytest.raises(ValueError, match="permits"):
        TokenBucket(BucketConfig(1, 0)).try_acquire(permits)


@pytest.mark.parametrize("capacity,rate", [(0, 1), (True, 1), (1, -1), (1, float("nan"))])
def test_rejects_invalid_config(capacity, rate):
    with pytest.raises(ValueError):
        BucketConfig(capacity, rate)
