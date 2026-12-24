# PulseGate 文档

[项目首页](../README.md)提供最短启动路径。本目录按任务区分主线操作指南、实验记录和历史资料。复现实验前先核对报告中的提交和配置。

## 使用与维护

| 任务 | 入口 |
| --- | --- |
| 在本地构建、启动两个上游、排查测试失败 | [开发指南](development.md) · [依赖版本与许可证](dependencies.md) |
| 启动容器、查看日志、调整端口和 DNS | [Docker Compose](docker-quickstart.md) |
| 理解请求如何转发、限流、超时和退出 | [网关运行行为](gateway.md) |
| 从旧版本升级 | [变更记录](../CHANGELOG.md) · [配置与构建迁移](config-migration.md) · [指标与 PromQL](metrics.md) |
| 定位 502、慢 DNS、正文截断、重复回调 | [故障复盘](incident-reviews.md) |
| 提交修改、查找回归证据 | [贡献约定](../CONTRIBUTING.md) · [开发交接](development-status.md) · [解析器 Fuzz](../tests/fuzz/README.md) |
| 评估后续工作与部署范围 | [A 线发布验收与 T 线性能优化](acceptance-plan.md) · [重构计划](refactoring-plan.md) · [远程开发与部署计划](pulsegate-remote-plan.md) |

## 实验报告

使用[压测工具](../benchmarks/README.md)时显式指定被测二进制，另建结果目录。核对完整正文与成功请求数后再比较吞吐和延迟。不同机器、不同代理路径的数字分开报告。

| 验证目标 | 证据 |
| --- | --- |
| v2.0 首轮候选、回退范围、Redmine 测试工单匿名回读 | [A0 验收基线](benchmarks/a0-acceptance-baseline.md) |
| 连接复用、排队和传输完整性 | [P0 故障基线](benchmarks/p0-proxy-baseline.md) · [P1 修复复测](benchmarks/p1-proxy-baseline.md) · [ECS 首轮回归](benchmarks/ecs-first-regression.md) |
| 删除缓存后上游请求数与吞吐 | [P2 代理对照](benchmarks/p2-proxy-baseline.md) |
| 大响应和慢客户端下的内存占用 | [P3 流式代理](benchmarks/p3-proxy-baseline.md) |
| 日志开销与连接池计时 | [P4 日志对照](benchmarks/p4-logging.md) · [P4 代理指标](benchmarks/p4-proxy-baseline.md) |
| 双实例能否共享同一配额，Redis 故障时如何降级 | [P5 双网关实验](benchmarks/p5-redis-quota.md) |

## 历史资料

[早期工作日志](work-log.md)和 [v1.0.0 发布记录](release-v1.0.md)保留当时的命令、版本和验收范围。当前启动参数与功能边界以主线指南为准。

早期回环实验包括 [v0.2.0 单线程](benchmarks/v0.2.0-single-thread.md)、[v0.4.0 多线程](benchmarks/v0.4.0-worker-comparison.md)、[v0.9.3 健康检查](benchmarks/v0.9.3-healthz-baseline.md)和 [v1.0.0 候选版健康检查](benchmarks/v1.0.0-rc.1-healthz-baseline.md)。这些结果不能代表经过上游的代理吞吐。
