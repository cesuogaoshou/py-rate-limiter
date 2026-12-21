# Python 分布式限流器

为 FastAPI 路由限制请求放行速率。单进程可使用线程安全的本地令牌桶，多个实例可通过 Redis 共享同一份额度。项目用两个真实 Uvicorn 进程复现 Redis 停止和恢复，比较暂停放行与本地降级的行为。

**Python 3.11+ · FastAPI · redis-py · Lua · pytest**

## 使用场景与策略

以订单接口为例，某个限流键允许短时间放行 10 个请求。桶有令牌时放行，令牌不足时返回 `429`。

| 模式 | 额度范围 | Redis 不可用时 |
| --- | --- | --- |
| 本地桶 | 每个进程一桶 | 无 Redis 依赖 |
| Redis + `deny` | 相同键的实例共享一桶 | 返回 `503`，暂停放行 |
| Redis + `local` | 正常时共享一桶 | 每个进程使用自己的本地桶，放行总量可能增加 |

## 架构

```mermaid
flowchart LR
    Client["HTTP 客户端"] --> A["FastAPI 实例 A"]
    Client --> B["FastAPI 实例 B"]
    A --> D1["路由限流依赖"]
    B --> D2["路由限流依赖"]
    D1 & D2 --> R[("Redis · 单键共享令牌桶")]
    D1 --> L1["进程 A 的本地桶"]
    D2 --> L2["进程 B 的本地桶"]
```

- **本地桶**。单调时钟计算补充间隔，锁保护计算与扣减。
- **共享桶**。Lua 脚本使用 Redis 服务端时间，将补充、扣减和写回合在一次单键原子操作中。多个实例对同一键使用同一容量和补充速率。
- **故障处理**。默认 Redis 超时预算为 0.2 秒，涵盖连接池等待。连接失败、超时或 Redis 加载中时按配置暂停或降级。响应头 `X-RateLimit-Backend` 标明实际使用的后端。

## 快速开始

在 PowerShell 中执行。默认使用本地桶，容量 10，每秒补充 2 个令牌。

```powershell
git clone https://github.com/cesuogaoshou/py-rate-limiter.git
cd py-rate-limiter
python -m venv .venv
$python = ".\.venv\Scripts\python.exe"
& $python -m pip install -e ".[dev]"
& $python -m uvicorn py_rate_limiter.app:create_app --factory --host 127.0.0.1 --port 8080
```

另开终端请求示例路由：

```powershell
curl.exe -i http://127.0.0.1:8080/demo/orders
1..20 | ForEach-Object { curl.exe -s -o NUL -w "%{http_code}`n" http://127.0.0.1:8080/demo/orders }
```

`GET /healthz` 探测应用进程，免限流。`200` 表示放行，`429` 表示额度不足，`503` 表示 Redis 不可用且采用停发策略。

也可以在同一个进程中直接调用：

```python
from py_rate_limiter import BucketConfig, TokenBucket

bucket = TokenBucket(BucketConfig(capacity=10, refill_per_second=2.0))
allowed = bucket.try_acquire(permits=3)
```

### 切换到 Redis

启动 Redis 后，在启动 Uvicorn 的同一终端设置以下参数。验证两实例共享时，分别使用不同端口，Redis URL、命名空间和桶参数保持相同。

```powershell
$env:RL_MODE = "redis"
$env:RL_REDIS_URL = "redis://127.0.0.1:6379/0"
$env:RL_NAMESPACE = "py-rate-limiter-demo"
$env:RL_CAPACITY = "10"
$env:RL_REFILL_PER_SECOND = "2"
$env:RL_REDIS_FAILURE = "local"
$env:RL_REDIS_TIMEOUT = "0.2"
```

将 `RL_REDIS_FAILURE` 改为 `deny` 可验证暂停放行。更改同一桶的配置时使用新的命名空间。异步 Python 调用、响应错误码和恢复语义见[架构文档](docs/ARCHITECTURE.md)。

## 实测与复现

历史验收使用两个 Uvicorn 进程和同一个真实 Redis。每个场景发起 80 个请求，并发 20，桶容量 10，补充速率为零。

| 场景 | 放行 | 429 | 503 |
| --- | ---: | ---: | ---: |
| 单实例本地桶 | 10 | 70 | 0 |
| 双实例共享 Redis | 10 | 70 | 0 |
| Redis 停止，两实例降级 | 20 | 60 | 0 |
| Redis 停止，停发策略 | 0 | 0 | 80 |
| Redis 恢复，AOF 保留已耗尽的桶 | 0 | 80 | 0 |

故障降级阶段每个进程各放行 10 条。在独立的单机环回延迟实验中，把连接池排队纳入操作预算后，降级场景 p95 从 2.126 秒降到 286 毫秒。开启真实 Redis 集成用例的回归共 23 项通过。实验配置与证据范围见[验收报告](docs/ACCEPTANCE.md)。

```powershell
& $python -m pytest -q
$redis = "D:\path\to\redis-server.exe"
& $python scripts/verify.py --redis-server $redis --mode check --output results/check.json
& $python scripts/verify.py --redis-server $redis --mode measure --requests 200 --concurrency 20 --rounds 5 --output results/measure.json
```

默认 pytest 跳过真实 Redis 测试，可设置 `RL_TEST_REDIS_URL` 启用。验证脚本需要可执行的 `redis-server`，自行在环回地址启动临时 Redis 和 Uvicorn，并对临时实例执行停启。Windows 的 Redis 获取方式见[验收报告](docs/ACCEPTANCE.md)。

[需求与范围](docs/REQUIREMENTS.md) · [架构与运行语义](docs/ARCHITECTURE.md) · [完整验收报告](docs/ACCEPTANCE.md)
