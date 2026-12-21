import logging
import os
from asyncio import timeout
from contextlib import asynccontextmanager
from dataclasses import dataclass
from math import isfinite

from fastapi import Depends, FastAPI, HTTPException, Request, Response
from redis.asyncio import Redis
from redis.asyncio.retry import Retry
from redis.backoff import NoBackoff
from redis.exceptions import (
    AuthenticationError,
    AuthorizationError,
    ConnectionError,
    RedisError,
    TimeoutError as RedisTimeout,
)

from .bucket import BucketConfig, TokenBucket
from .redis_bucket import BucketConfigConflict, RedisTokenBucket

BACKEND_HEADER = "X-RateLimit-Backend"
logger = logging.getLogger(__name__)


@dataclass(frozen=True, slots=True)
class Settings:
    mode: str
    bucket: BucketConfig
    redis_url: str
    namespace: str
    failure_policy: str
    redis_timeout: float

    def __post_init__(self) -> None:
        if self.mode not in {"local", "redis"}:
            raise ValueError("RL_MODE must be local or redis")
        if self.failure_policy not in {"deny", "local"}:
            raise ValueError("RL_REDIS_FAILURE must be deny or local")
        if not self.namespace.strip():
            raise ValueError("RL_NAMESPACE must not be blank")
        if not isfinite(self.redis_timeout) or self.redis_timeout <= 0:
            raise ValueError("RL_REDIS_TIMEOUT must be finite and positive")

    @property
    def redis_key(self) -> str:
        return f"{self.namespace}:tb:v1:demo:orders"

    @classmethod
    def from_env(cls) -> "Settings":
        return cls(
            mode=os.getenv("RL_MODE", "local"),
            bucket=BucketConfig(
                int(os.getenv("RL_CAPACITY", "10")),
                float(os.getenv("RL_REFILL_PER_SECOND", "2")),
            ),
            redis_url=os.getenv("RL_REDIS_URL", "redis://127.0.0.1:6379/0"),
            namespace=os.getenv("RL_NAMESPACE", "py-rate-limiter"),
            failure_policy=os.getenv("RL_REDIS_FAILURE", "deny"),
            redis_timeout=float(os.getenv("RL_REDIS_TIMEOUT", "0.2")),
        )


def rejection(status: int, code: str, backend: str) -> HTTPException:
    return HTTPException(
        status_code=status, detail={"code": code}, headers={BACKEND_HEADER: backend}
    )


async def enforce_rate_limit(request: Request, response: Response) -> None:
    state = request.app.state
    backend = "local"
    if state.redis_bucket is None:
        allowed = state.local_bucket.try_acquire()
    else:
        backend = "redis"
        try:
            async with timeout(state.settings.redis_timeout):
                allowed = await state.redis_bucket.try_acquire()
        except BucketConfigConflict:
            logger.error("Rate-limit configuration conflict for %s", state.settings.redis_key)
            raise rejection(500, "bucket_config_conflict", backend) from None
        except (AuthenticationError, AuthorizationError):
            logger.error("Redis rejected rate-limiter credentials or permissions")
            raise rejection(500, "redis_error", backend) from None
        except (ConnectionError, RedisTimeout, TimeoutError):
            if state.settings.failure_policy == "deny":
                raise rejection(503, "redis_unavailable", "unavailable") from None
            backend = "local-fallback"
            allowed = state.local_bucket.try_acquire()
        except RedisError:
            logger.error("Redis rejected the rate-limit operation", exc_info=True)
            raise rejection(500, "redis_error", backend) from None

    if not allowed:
        raise rejection(429, "rate_limited", backend)
    response.headers[BACKEND_HEADER] = backend


def create_app(settings: Settings | None = None) -> FastAPI:
    settings = settings or Settings.from_env()

    @asynccontextmanager
    async def lifespan(app: FastAPI):
        app.state.settings = settings
        app.state.local_bucket = TokenBucket(settings.bucket)
        app.state.redis_bucket = None
        if settings.mode == "local":
            yield
            return

        async with Redis.from_url(
            settings.redis_url,
            socket_connect_timeout=settings.redis_timeout,
            socket_timeout=settings.redis_timeout,
            retry=Retry(NoBackoff(), 0),
        ) as client:
            app.state.redis_bucket = RedisTokenBucket(
                client, settings.redis_key, settings.bucket
            )
            yield

    app = FastAPI(title="Python Rate Limiter", version="0.1.0", lifespan=lifespan)

    @app.get("/healthz")
    async def health() -> dict[str, str]:
        return {"status": "ok"}

    @app.get("/demo/orders", dependencies=[Depends(enforce_rate_limit)])
    async def demo_orders() -> dict[str, str]:
        return {"status": "accepted"}

    return app
