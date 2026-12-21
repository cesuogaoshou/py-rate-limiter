# Python Rate Limiter

一个独立的 Python 后端练习项目，演示线程安全的本地令牌桶、Redis Lua 原子扣减、FastAPI 依赖接入和 Redis 故障降级。

## 安装并启动

需要 Python 3.11 或更高版本。以下命令在项目根目录运行，示例使用 PowerShell。

```powershell
python -m venv .venv
$python = ".\.venv\Scripts\python.exe"
& $python -m pip install -e ".[dev]"
& $python -m uvicorn py_rate_limiter.app:create_app --factory --host 127.0.0.1 --port 8080
```

在另一个终端请求示例路由。`GET /healthz` 只探测 FastAPI 进程，Redis 停止时仍可返回 200，探活请求免限流。

```powershell
curl.exe -i http://127.0.0.1:8080/demo/orders
1..20 | ForEach-Object { curl.exe -s -o NUL -w "%{http_code}`n" http://127.0.0.1:8080/demo/orders }
```

## 独立 Python API

```python
from py_rate_limiter import BucketConfig, TokenBucket

bucket = TokenBucket(BucketConfig(capacity=10, refill_per_second=2.0))
allowed = bucket.try_acquire(permits=3)
```

`TokenBucket.try_acquire()` 是同步方法，可由同一进程中的多个线程共享。多个进程各有自己的桶。异步 Redis API 是 `RedisTokenBucket(client, key, config)` 和 `await bucket.try_acquire(permits=1)`，由调用方管理异步 Redis 客户端。

## 切换到 Redis

启动一个可访问的 Redis 实例后设置以下参数，再用同一条 Uvicorn 命令启动。两实例共享额度时，用不同的 `--port`，并使用相同的 Redis URL、命名空间、容量和补充速率。

```powershell
$env:RL_MODE = "redis"
$env:RL_REDIS_URL = "redis://127.0.0.1:6379/0"
$env:RL_NAMESPACE = "py-rate-limiter-demo"
$env:RL_CAPACITY = "10"
$env:RL_REFILL_PER_SECOND = "2"
$env:RL_REDIS_FAILURE = "local"
$env:RL_REDIS_TIMEOUT = "0.2"
```

默认模式为 `local`，容量 10，补充速率每秒 2 个令牌。Redis 模式默认故障策略为 `deny`，单次 Redis 操作的超时预算默认为 0.2 秒，涵盖连接池等待。配置 `local` 时，连接失败、超时或 Redis 正在加载会使用当前进程的本地桶。同键配置变更时更换命名空间，详见[架构与运行语义](docs/ARCHITECTURE.md)。

| HTTP 状态 | `detail.code` | `X-RateLimit-Backend` |
| --- | --- | --- |
| 200 放行 | — | `local`、`redis` 或 `local-fallback` |
| 429 额度不足 | `rate_limited` | `local`、`redis` 或 `local-fallback` |
| 503 Redis 不可用，策略为 `deny` | `redis_unavailable` | `unavailable` |
| 500 同键配置冲突 | `bucket_config_conflict` | `redis` |
| 500 Redis 鉴权或执行错误 | `redis_error` | `redis` |

## 测试与双实例复现

```powershell
& $python -m pytest -q
```

默认只运行离线回归。有独立 Redis 时可以设置 `RL_TEST_REDIS_URL` 再跑 pytest。集成测试为每个用例创建唯一键，结束时只删除该键。

双实例验证需要一个可直接运行的 `redis-server` 可执行文件。Linux 可使用本机安装的 Redis。Windows 本轮使用社区提供的 Redis 8.12.2 MSYS2 构建，下载和校验步骤见[本轮验收报告](docs/ACCEPTANCE.md)。脚本自己在环回地址启动 Redis 和 Uvicorn，使用临时数据目录和动态端口，无需提前启动服务。

```powershell
$redis = "D:\path\to\redis-server.exe"
& $python scripts/verify.py --redis-server $redis --mode check --output results/check.json
& $python scripts/verify.py --redis-server $redis --mode measure --requests 200 --concurrency 20 --rounds 5 --output results/measure.json
```

`check` 会运行真实 Redis 集成测试并断言各场景的放行数、拒绝数、响应标记和降级分配。`measure` 采集独立的小规模延迟样本。两个模式都会对同一个 Redis 实例真实执行停止和重启。

项目范围见[首版需求](docs/REQUIREMENTS.md)，移植依据与故障语义见[架构](docs/ARCHITECTURE.md)，命令、环境和实测结果见[验收报告](docs/ACCEPTANCE.md)。
