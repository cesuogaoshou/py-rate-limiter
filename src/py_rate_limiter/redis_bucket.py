from importlib.resources import files

from redis.asyncio import Redis

from .bucket import BucketConfig, validate_permits

SCRIPT = files(__package__).joinpath("token_bucket.lua").read_text(encoding="utf-8")
MAX_FILL_MS = 2**51


class BucketConfigConflict(Exception):
    """The Redis key already stores a bucket with a different configuration."""


class RedisTokenBucket:
    """An async token bucket. The caller owns the supplied Redis client."""

    def __init__(self, client: Redis, key: str, config: BucketConfig) -> None:
        rate = config.refill_per_second
        if rate and config.capacity * 1000 / rate > MAX_FILL_MS:
            raise ValueError("Redis bucket refill time exceeds representable TTL")
        self._client = client
        self._key = key
        self._capacity = str(config.capacity)
        self._rate = repr(rate if rate else 0.0)
        self._max_permits_arg = config.capacity + 1

    async def try_acquire(self, permits: int = 1) -> bool:
        validate_permits(permits)
        # All amounts above capacity have the same result, including in Lua.
        result = await self._client.eval(
            SCRIPT,
            1,
            self._key,
            self._capacity,
            self._rate,
            min(permits, self._max_permits_arg),
        )
        if result == 2:
            raise BucketConfigConflict(self._key)
        return result == 1
