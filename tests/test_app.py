import asyncio
from contextlib import asynccontextmanager
from dataclasses import replace

import httpx
import pytest
from redis.exceptions import AuthenticationError, ConnectionError, TimeoutError

from py_rate_limiter import BucketConfig
from py_rate_limiter.app import BACKEND_HEADER, Settings, create_app
from py_rate_limiter.redis_bucket import BucketConfigConflict

pytestmark = pytest.mark.anyio
SETTINGS = Settings("redis", BucketConfig(1, 0), "redis://localhost", "test", "deny", 0.2)
ROUTE = "/demo/orders"


@asynccontextmanager
async def http_client(settings):
    app = create_app(settings)
    async with app.router.lifespan_context(app):
        transport = httpx.ASGITransport(app=app)
        async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
            yield app, client


async def test_local_limit_and_liveness():
    async with http_client(replace(SETTINGS, mode="local")) as (_, client):
        assert (await client.get("/healthz")).status_code == 200
        first = await client.get(ROUTE)
        second = await client.get(ROUTE)
        assert (first.status_code, second.status_code) == (200, 429)
        assert first.headers[BACKEND_HEADER] == second.headers[BACKEND_HEADER] == "local"
        assert second.json()["detail"]["code"] == "rate_limited"


@pytest.mark.parametrize(
    "error,status,code",
    [
        (ConnectionError, 503, "redis_unavailable"),
        (TimeoutError, 503, "redis_unavailable"),
        (AuthenticationError, 500, "redis_error"),
        (BucketConfigConflict, 500, "bucket_config_conflict"),
    ],
)
async def test_error_codes(monkeypatch, error, status, code):
    async def fail():
        raise error()

    async with http_client(SETTINGS) as (app, client):
        monkeypatch.setattr(app.state.redis_bucket, "try_acquire", fail)
        result = await client.get(ROUTE)
        assert result.status_code == status
        assert result.json()["detail"]["code"] == code
        assert result.headers[BACKEND_HEADER] == ("unavailable" if status == 503 else "redis")


async def test_fallback_uses_one_local_bucket_and_recovers_next_request(monkeypatch):
    outcomes = iter([TimeoutError(), TimeoutError(), False])

    async def acquire():
        outcome = next(outcomes)
        if isinstance(outcome, Exception):
            raise outcome
        return outcome

    async with http_client(replace(SETTINGS, failure_policy="local")) as (app, client):
        monkeypatch.setattr(app.state.redis_bucket, "try_acquire", acquire)
        responses = [await client.get(ROUTE) for _ in range(3)]
        assert [r.status_code for r in responses] == [200, 429, 429]
        assert [r.headers[BACKEND_HEADER] for r in responses] == [
            "local-fallback", "local-fallback", "redis"
        ]


async def test_configuration_conflict_cannot_use_fallback(monkeypatch):
    async def conflict():
        raise BucketConfigConflict()

    async with http_client(replace(SETTINGS, failure_policy="local")) as (app, client):
        monkeypatch.setattr(app.state.redis_bucket, "try_acquire", conflict)
        response = await client.get(ROUTE)
        assert response.status_code == 500
        assert response.json()["detail"]["code"] == "bucket_config_conflict"


async def test_deadline_covers_waiting_for_redis_operation(monkeypatch):
    pending = asyncio.Event()

    async def wait_for_connection():
        await pending.wait()

    settings = replace(SETTINGS, failure_policy="local", redis_timeout=0.02)
    async with http_client(settings) as (app, client):
        monkeypatch.setattr(app.state.redis_bucket, "try_acquire", wait_for_connection)
        result = await asyncio.wait_for(client.get(ROUTE), timeout=2)
        assert result.status_code == 200
        assert result.headers[BACKEND_HEADER] == "local-fallback"
