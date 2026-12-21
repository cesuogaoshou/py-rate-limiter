import asyncio
import json
import os
from uuid import uuid4

import pytest
from redis.asyncio import Redis

from py_rate_limiter import BucketConfig
from py_rate_limiter.redis_bucket import BucketConfigConflict, RedisTokenBucket


pytestmark = pytest.mark.anyio


@pytest.fixture
async def redis_bucket_state():
    url = os.getenv("RL_TEST_REDIS_URL")
    if not url:
        pytest.skip("set RL_TEST_REDIS_URL to run against real Redis")

    key = f"py-rate-limiter:test:{uuid4().hex}"
    async with Redis.from_url(url, socket_timeout=2, socket_connect_timeout=2) as redis:
        await redis.ping()
        try:
            yield redis, key
        finally:
            await redis.delete(key)


async def test_concurrent_clients_share_capacity_and_zero_rate_persists(redis_bucket_state):
    redis, key = redis_bucket_state
    config = BucketConfig(9, 0)
    async with Redis.from_url(os.environ["RL_TEST_REDIS_URL"], socket_timeout=2) as other:
        buckets = [RedisTokenBucket(redis, key, config), RedisTokenBucket(other, key, config)]
        decisions = await asyncio.gather(*(buckets[i % 2].try_acquire() for i in range(60)))
    assert sum(decisions) == 9
    assert await redis.pttl(key) == -1


async def test_config_conflict_leaves_state_intact(redis_bucket_state):
    redis, key = redis_bucket_state
    first = RedisTokenBucket(redis, key, BucketConfig(5, 0))
    assert await first.try_acquire(3)
    saved = await redis.get(key)
    with pytest.raises(BucketConfigConflict):
        await RedisTokenBucket(redis, key, BucketConfig(4, 0)).try_acquire()
    with pytest.raises(BucketConfigConflict):
        await RedisTokenBucket(redis, key, BucketConfig(5, 1)).try_acquire()
    assert await redis.get(key) == saved
    assert await RedisTokenBucket(redis, key, BucketConfig(5, -0.0)).try_acquire(2)
    assert not await first.try_acquire()


async def test_redis_refill_and_capacity_after_idle_expiration(redis_bucket_state):
    redis, key = redis_bucket_state
    limiter = RedisTokenBucket(redis, key, BucketConfig(3, 3))
    assert await limiter.try_acquire(3)
    assert 0 < await redis.pttl(key) <= 1001
    state = json.loads(await redis.get(key))
    state["last"] = str(int(state["last"]) - 700)
    await redis.set(key, json.dumps(state), keepttl=True)
    assert await limiter.try_acquire(2)
    for _ in range(50):
        if not await redis.exists(key):
            break
        await asyncio.sleep(0.04)
    assert not await redis.exists(key)
    assert not await limiter.try_acquire(4)
    assert await limiter.try_acquire(3)


async def test_redis_clock_rollback_preserves_high_water_mark(redis_bucket_state):
    redis, key = redis_bucket_state
    limiter = RedisTokenBucket(redis, key, BucketConfig(1, 1))
    assert await limiter.try_acquire()
    state = json.loads(await redis.get(key))
    state["last"] = str(int(state["last"]) + 5000)
    await redis.set(key, json.dumps(state), keepttl=True)
    assert not await limiter.try_acquire()
    assert json.loads(await redis.get(key))["last"] == state["last"]
    assert await redis.pttl(key) > 4000
