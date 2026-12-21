from collections.abc import Callable
from dataclasses import dataclass
from math import isfinite
from threading import Lock
from time import monotonic_ns

MAX_CAPACITY = 2**31 - 1
NANOS_PER_SECOND = 1_000_000_000


@dataclass(frozen=True, slots=True)
class BucketConfig:
    capacity: int
    refill_per_second: float

    def __post_init__(self) -> None:
        if type(self.capacity) is not int or not 1 <= self.capacity <= MAX_CAPACITY:
            raise ValueError(f"capacity must be an integer in [1, {MAX_CAPACITY}]")
        if type(self.refill_per_second) not in (int, float):
            raise ValueError("refill_per_second must be finite and nonnegative")
        try:
            rate = float(self.refill_per_second)
        except OverflowError:
            raise ValueError("refill_per_second must be finite and nonnegative") from None
        if not isfinite(rate) or rate < 0:
            raise ValueError("refill_per_second must be finite and nonnegative")
        object.__setattr__(self, "refill_per_second", rate)


def validate_permits(permits: int) -> None:
    if type(permits) is not int or permits <= 0:
        raise ValueError("permits must be a positive integer")


class TokenBucket:
    """A synchronous, thread-safe token bucket within one process."""

    def __init__(
        self, config: BucketConfig, *, clock_ns: Callable[[], int] = monotonic_ns
    ) -> None:
        self._config = config
        self._clock_ns = clock_ns
        self._lock = Lock()
        self._tokens = float(config.capacity)
        self._last_refill = clock_ns()

    def try_acquire(self, permits: int = 1) -> bool:
        validate_permits(permits)
        with self._lock:
            now = self._clock_ns()
            elapsed = (now - self._last_refill) / NANOS_PER_SECOND
            self._tokens = min(
                self._config.capacity,
                self._tokens + elapsed * self._config.refill_per_second,
            )
            self._last_refill = now
            if self._tokens < permits:
                return False
            self._tokens -= permits
            return True
