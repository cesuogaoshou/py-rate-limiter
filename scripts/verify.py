"""Run the Redis stop/start acceptance test on a private loopback instance."""

import argparse
import asyncio
import json
import math
import os
import platform
import socket
import subprocess
import sys
from collections import Counter
from contextlib import ExitStack, contextmanager
from dataclasses import dataclass
from datetime import datetime, timezone
from importlib.metadata import version
from pathlib import Path
from tempfile import TemporaryDirectory
from time import monotonic, perf_counter, sleep
from uuid import uuid4

import httpx
from redis import Redis
from redis.exceptions import ConnectionError, TimeoutError as RedisTimeout

HOST = "127.0.0.1"
CAPACITY = 10
REDIS_TIMEOUT = 0.2
BACKEND = "X-RateLimit-Backend"


def free_port():
    with socket.socket() as listener:
        listener.bind((HOST, 0))
        return listener.getsockname()[1]


def stop_process(process):
    if process.poll() is None:
        process.terminate()
        try:
            process.wait(timeout=5)
        except subprocess.TimeoutExpired:
            process.kill()
            process.wait(timeout=5)


def wait_ready(process, probe, label):
    deadline = monotonic() + 12
    while process.poll() is None and monotonic() < deadline:
        try:
            if probe():
                return
        except (httpx.TransportError, ConnectionError, RedisTimeout):
            pass
        sleep(0.05)
    raise RuntimeError(f"{label} did not become ready (exit code: {process.poll()})")


class PrivateRedis:
    def __init__(self, executable, directory):
        self.directory = directory
        self.port = free_port()
        self.password = uuid4().hex
        self.url = f"redis://:{self.password}@{HOST}:{self.port}/0"
        self.command = [
            str(executable), "--bind", HOST, "--port", str(self.port),
            "--requirepass", self.password, "--appendonly", "yes",
            "--appendfsync", "always", "--logfile", "redis.log",
        ]
        self.process = None

    def start(self):
        client = Redis.from_url(self.url, socket_connect_timeout=0.25, socket_timeout=2)
        self.process = subprocess.Popen(self.command, cwd=self.directory)
        try:
            with client:
                wait_ready(self.process, client.ping, "Redis")
                return client.info("server")
        except Exception:
            log = self.directory / "redis.log"
            if log.exists():
                print(log.read_text(encoding="utf-8", errors="replace")[-3000:], file=sys.stderr)
            raise

    def stop(self):
        if self.process is None or self.process.poll() is not None:
            raise RuntimeError("Redis exited before the planned shutdown")
        with Redis.from_url(self.url, socket_connect_timeout=1, socket_timeout=3) as client:
            try:
                client.execute_command("SHUTDOWN", "NOSAVE")
            except ConnectionError:
                pass  # Redis closes this connection after a successful shutdown.
        if self.process.wait(timeout=10) != 0:
            raise RuntimeError("Redis did not shut down cleanly")

    def cleanup(self):
        if self.process is not None:
            stop_process(self.process)


@contextmanager
def app_process(mode, namespace, redis_url, policy="local"):
    port = free_port()
    url = f"http://{HOST}:{port}"
    env = os.environ | {
        "RL_MODE": mode,
        "RL_NAMESPACE": namespace,
        "RL_CAPACITY": str(CAPACITY),
        "RL_REFILL_PER_SECOND": "0",
        "RL_REDIS_URL": redis_url,
        "RL_REDIS_FAILURE": policy,
        "RL_REDIS_TIMEOUT": str(REDIS_TIMEOUT),
    }
    process = subprocess.Popen(
        [
            sys.executable, "-m", "uvicorn", "py_rate_limiter.app:create_app",
            "--factory", "--host", HOST, "--port", str(port), "--workers", "1",
            "--log-level", "warning", "--no-access-log",
        ],
        env=env,
    )
    try:
        with httpx.Client(timeout=0.5, trust_env=False) as client:
            wait_ready(
                process, lambda: client.get(f"{url}/healthz").status_code == 200, "FastAPI"
            )
        yield url
    finally:
        stop_process(process)


@dataclass(frozen=True)
class Sample:
    target: int
    status: int
    backend: str
    code: str | None
    ms: float


async def traffic(targets, requests, concurrency):
    async with httpx.AsyncClient(
        timeout=5, trust_env=False, limits=httpx.Limits(
            max_connections=concurrency, max_keepalive_connections=concurrency
        )
    ) as client:
        warmup = await asyncio.gather(*(
            client.get(f"{targets[lane % len(targets)]}/healthz")
            for lane in range(concurrency)
        ))
        for response in warmup:
            response.raise_for_status()

        async def worker(lane):
            target = lane % len(targets)
            samples = []
            for _ in range(lane, requests, concurrency):
                start = perf_counter()
                reply = await client.get(f"{targets[target]}/demo/orders")
                ms = (perf_counter() - start) * 1000
                code = reply.json()["detail"]["code"] if reply.status_code >= 400 else None
                samples.append(Sample(target, reply.status_code, reply.headers[BACKEND], code, ms))
            return samples

        by_lane = await asyncio.gather(*(worker(lane) for lane in range(concurrency)))
    return [sample for lane in by_lane for sample in lane]


def summarize(samples):
    ordered = sorted(sample.ms for sample in samples)
    return {
        "statuses": dict(sorted(Counter(sample.status for sample in samples).items())),
        "backend": sorted({sample.backend for sample in samples}),
        "latency_ms": {
            f"p{percentile}": round(ordered[math.ceil(len(ordered) * percentile / 100) - 1], 3)
            for percentile in (50, 95, 99)
        },
    }


def run_round(server, args):
    namespace = f"py-rate-limiter:verify:{uuid4().hex}"
    results = {}

    def exercise(name, targets, allowed, backend, denied=429):
        samples = asyncio.run(traffic(targets, args.requests, args.concurrency))
        codes = {429: "rate_limited", 503: "redis_unavailable"}
        per_target = [
            summarize([sample for sample in samples if sample.target == index])
            for index in range(len(targets))
        ]
        summary = summarize(samples)
        print(f"{name}: {summary} per app: {[entry['statuses'] for entry in per_target]}", flush=True)
        expected = {status: count for status, count in (
            (200, allowed), (denied, args.requests - allowed)
        ) if count}
        if summary["statuses"] != expected or summary["backend"] != [backend] or any(
            sample.code != codes.get(sample.status) for sample in samples
        ):
            raise RuntimeError(f"{name}: expected {expected} via {backend}")
        if name == "redis_down_local" and any(
            entry["statuses"].get(200) != CAPACITY for entry in per_target
        ):
            raise RuntimeError("Each app must admit exactly its own fallback capacity")
        results[name] = (samples, summary | {"per_app": per_target})

    with app_process("local", namespace, server.url) as single:
        exercise("one_local", [single], CAPACITY, "local")

    with ExitStack() as stack:
        targets = [stack.enter_context(app_process("redis", namespace, server.url)) for _ in range(2)]
        exercise("two_shared", targets, CAPACITY, "redis")
        server.stop()
        exercise("redis_down_local", targets, 2 * CAPACITY, "local-fallback")
        if args.mode == "check":
            with app_process("redis", namespace, server.url, policy="deny") as deny:
                exercise("redis_down_deny", [deny], 0, "unavailable", denied=503)
        server.start()
        exercise("redis_restored", targets, 0, "redis")

    return results


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--redis-server", required=True, type=Path)
    parser.add_argument("--mode", choices=("check", "measure"), default="check")
    parser.add_argument("--requests", type=int, default=80)
    parser.add_argument("--concurrency", type=int, default=20)
    parser.add_argument("--rounds", type=int, default=1)
    parser.add_argument("--output", type=Path)
    args = parser.parse_args()
    if not args.redis_server.is_file():
        parser.error("--redis-server must identify an executable file")
    if (
        args.rounds < 1
        or args.requests < 2 * CAPACITY + 2
        or args.requests % 2
        or args.concurrency % 2
        or not 2 <= args.concurrency <= args.requests
    ):
        parser.error("use positive rounds, even requests >= 22 and even concurrency in [2, requests]")

    with TemporaryDirectory(prefix="py-rate-limiter-") as temp:
        server = PrivateRedis(args.redis_server.resolve(), Path(temp))
        try:
            redis_info = server.start()
            if args.mode == "check":
                subprocess.run(
                    [sys.executable, "-m", "pytest", "-q"],
                    env=os.environ | {"RL_TEST_REDIS_URL": server.url},
                    check=True,
                )
            rounds = [run_round(server, args) for _ in range(args.rounds)]
            server.stop()
        finally:
            server.cleanup()

    report = {
        "mode": args.mode,
        "finished_at_utc": datetime.now(timezone.utc).isoformat(),
        "platform": platform.platform(),
        "python": platform.python_version(),
        "packages": {name: version(name) for name in ("fastapi", "redis", "httpx", "uvicorn", "pytest")},
        "redis_version": redis_info["redis_version"],
        "redis_os": redis_info["os"],
        "capacity": CAPACITY,
        "refill_per_second": 0,
        "redis_timeout_seconds": REDIS_TIMEOUT,
        "requests_per_scenario_per_round": args.requests,
        "concurrency_per_round": args.concurrency,
        "rounds": [{name: result[1] for name, result in batch.items()} for batch in rounds],
        "pooled": {
            name: summarize([sample for batch in rounds for sample in batch[name][0]])
            for name in rounds[0]
        },
    }
    if args.output:
        args.output.parent.mkdir(parents=True, exist_ok=True)
        args.output.write_text(json.dumps(report, indent=2) + "\n", encoding="utf-8")
    print(json.dumps(report["pooled"], indent=2))


if __name__ == "__main__":
    main()
