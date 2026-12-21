# 协作约定

- 接手时先读本文件和 `agent/TASK.md`。从干净检出接手时，参阅 README 及其中链接的项目文档。
- README 维护启动、使用和复现入口。`docs/REQUIREMENTS.md` 维护范围和验收条件，`docs/ARCHITECTURE.md` 维护运行语义，`docs/ACCEPTANCE.md` 记录实测证据。当前任务进度只记在 `agent/TASK.md`。
- 首版只在本地工作。Java 版 `D:\demo\Distributed-RateLimiter` 是移植参考，`D:\demo\erp-agent` 是独立项目。变更范围限本目录。
- 测试用私有 Redis 或每次运行唯一的测试键。Redis 停止和重启操作只作用于验证脚本启动的实例。
- 行为改动后运行 `python -m pytest -q`。涉及 Redis 原子性、故障或 HTTP 契约时，再按 README 运行 `scripts/verify.py --mode check`。
