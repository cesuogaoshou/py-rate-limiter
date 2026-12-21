# 首版验收报告

## Windows 的 Redis 准备步骤

本轮选择了 Redis Windows 社区构建。Docker Desktop 本机启动时出现 `dockerInference` 套接字错误。以下命令下载同版 MSYS2 构建，先校验发布页的 SHA-256，再解压到本项目的忽略目录里。[Redis 8.12.2 for Windows 发布页](https://github.com/redis-windows/redis-windows/releases/tag/8.12.2)

```powershell
$python = ".\.venv\Scripts\python.exe"
$dir = "results\redis-portable"
New-Item -ItemType Directory -Path $dir -Force | Out-Null
$asset = "Redis-8.12.2-Windows-x64-msys2.zip"
$zip = Join-Path $dir $asset
curl.exe --fail --location --retry 2 --max-time 1800 `
  "https://github.com/redis-windows/redis-windows/releases/download/8.12.2/$asset" -o $zip
if ($LASTEXITCODE -ne 0) { throw "Redis 下载失败" }
if ((Get-FileHash -LiteralPath $zip).Hash -ne "885BBE7C561448D65B7330A74B173A215A9003EF6299EAF765D6E0F9F775C16A") {
    throw "Redis 文件 SHA-256 校验失败"
}
Expand-Archive -LiteralPath $zip -DestinationPath $dir -Force
$redis = (Get-ChildItem -LiteralPath $dir -Filter redis-server.exe -Recurse | Select-Object -First 1).FullName
& $redis --version
```

## 计数和延迟口径

每轮使用新的命名空间。所有场景容量 10、补充速率 0，每个 HTTP 请求消耗一个令牌。比较两台 FastAPI 实例时，脚本把请求等量分给两个独立 Uvicorn 进程，每个进程只启动一个 worker。客户端与服务端都在同一台主机，用 HTTP 和 Redis TCP 环回连接。

验证脚本仅管理自己启动的 Redis，使用临时数据目录、随机端口、口令和 AOF。启用 `appendfsync always`，停机时执行 `SHUTDOWN NOSAVE`，接着用原数据目录和端口重启，故障前的零补充桶余额为零。两个共享 Redis 的应用进程在整个故障窗口中持续运行。

每个场景先发 `/healthz` 预热 HTTP 连接。延迟用客户端 `perf_counter()` 从发起请求计到收到完整响应，覆盖 HTTP、FastAPI 和 Redis 路径。p50、p95、p99 取最近秩，测量轮次合并样本后计算分位数。Redis 进程启停与探活耗时在采样范围之外。

## 本轮环境

- 2026-12-19，Windows 11 家庭中文版 10.0.22631，Intel Core i9-12900H（14 核、20 逻辑处理器），同机环回，无 TLS。
- Python 3.13.2，FastAPI 0.168.3，Uvicorn 0.58.0，redis-py 6.4.0，HTTPX 0.29.0，pytest 9.2.0。
- 真实 Redis 8.12.2，64 位 MSYS2 Windows 构建，发布包 SHA-256 校验通过。本轮网络下载用 HTTP 分段取回同一个发布包。

## 正确性回归

在项目根目录实际运行的命令如下。离线命令在没有 `RL_TEST_REDIS_URL` 的环境中运行。第一次执行双实例脚本时，Redis 启动探针因一次连接超时提前退出。把探针改成在启动期限内持续探测后，重跑同一条命令并完成验收。

```powershell
& $python -m pip install -e ".[dev]"
& $python -m pytest -q
& $python -m pip check
& $python -m pip wheel . --no-deps --wheel-dir results\wheel
& $python scripts/verify.py --redis-server $redis --mode check --output results/check.json
```

- 离线回归 19 项通过，4 项真实 Redis 用例按配置跳过。依赖检查通过。生成的 wheel 安装到独立目标目录后，已验证可导入本地桶并加载包内的 Lua 文件。
- `check` 在独立 Redis 上运行，23 项测试全部通过。覆盖本地并发扣减与补充、Redis 并发和配置冲突、补充与过期、零补充持久化、模拟 Redis 时钟回拨，以及在 Redis 操作排队时触发的超时。
- 双实例每个场景 80 请求、20 个并发请求通道。下面的延迟是这一轮正确性验证的附带记录。

| 场景 | 200 | 429 | 503 | 每实例 200 / 429 / 503 | p50 / p95 / p99（ms） |
| --- | ---: | ---: | ---: | --- | --- |
| 单实例本地桶 | 10 | 70 | 0 | 10/70/0 | 119.218 / 497.170 / 804.234 |
| 双实例共享 Redis | 10 | 70 | 0 | 5/35/0、5/35/0 | 89.207 / 419.141 / 590.987 |
| Redis 停止，两实例降级 | 20 | 60 | 0 | 10/30/0、10/30/0 | 218.168 / 334.793 / 359.260 |
| Redis 停止，停发策略 | 0 | 0 | 80 | 0/0/80 | 217.112 / 354.387 / 383.246 |
| Redis 恢复，沿用已耗尽的共享桶 | 0 | 80 | 0 | 0/40/0、0/40/0 | 78.019 / 389.779 / 519.457 |

共享 Redis 阶段两实例总计放行 10 条。Redis 停止后每实例各自放行 10 条，所以共享桶用尽后的故障窗口又放行 20 条，两个阶段合计放行 30 条。恢复阶段响应头全部变回 `redis`，80 条请求全部 429，证实共享桶沿用停机前余额。停发策略通过 503 与正常超限的 429 区分。

## 独立的延迟测量

```powershell
& $python scripts/verify.py --redis-server $redis --mode measure --requests 200 --concurrency 20 --rounds 5 --output results/measure.json
```

同一配置下运行 5 轮，每场景每轮 200 请求、20 个并发请求通道，共 4,000 个样本。表中每场景汇总自己的 1,000 个样本。五轮的各场景放行数均符合预期，双实例降级的每个进程每轮均放行 10 条。

| 场景 | 200 | 429 | 503 | p50（ms） | p95（ms） | p99（ms） |
| --- | ---: | ---: | ---: | ---: | ---: | ---: |
| 单实例本地桶 | 50 | 950 | 0 | 82.409 | 516.633 | 779.415 |
| 双实例共享 Redis | 50 | 950 | 0 | 79.425 | 418.807 | 725.780 |
| Redis 停止，两实例降级 | 100 | 900 | 0 | 218.314 | 285.542 | 340.821 |
| Redis 恢复，沿用已耗尽的共享桶 | 0 | 1000 | 0 | 77.657 | 438.596 | 866.062 |

初次测量只设置了 Redis 连接和命令各自的超时，降级场景 p95 为 2126.017 ms。单连接闭端口探针约 203 ms，代码核对发现 redis-py 6.4.0 连接池持锁等待连接建立，并发请求的排队会累积。把整个 Redis 操作纳入 0.2 秒预算并重跑同样的五轮后，降级 p95 为 285.542 ms。HTTP 延迟还包含 Redis 操作预算之外的客户端、HTTP 和应用调度时间。

本轮证据覆盖单机小规模 HTTP 流量与保留数据的受控重启。跨主机网络、Redis 崩溃后丢失状态、主从切换、网络分区和持续负载下的吞吐需要各自的实测。各场景响应状态分布不同，且使用了按命令刷盘的本机 Redis，这些分位数仅适用于记录的工作负载。
