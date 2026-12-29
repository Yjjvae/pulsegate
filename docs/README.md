# PulseGate 文档

[项目首页](../README.md)提供最短启动路径。按任务区分**现行唯一入口**、历史设计/验证证据与实验记录；使用当前规则而非旧阶段命令，复现实验前核对报告中对应的源码、工具、制品和配置。

## 使用与维护

| 任务 | 入口 |
| --- | --- |
| 在本地构建、启动两个上游、排查测试失败 | [开发指南](development.md) · [依赖版本与许可证](dependencies.md) |
| 启动容器、查看日志、调整端口和 DNS | [Docker Compose](docker-quickstart.md) |
| 理解请求如何转发、限流、超时和退出 | [网关运行行为](gateway.md) |
| 从旧版本升级 | [变更记录](../CHANGELOG.md) · [配置与构建迁移](config-migration.md) · [指标与 PromQL](metrics.md) |
| 定位 502、慢 DNS、正文截断、重复回调 | [故障复盘](incident-reviews.md) |
| 提交修改、验证代码或解析器 | [贡献约定](../CONTRIBUTING.md) · [开发指南](development.md) · [解析器 Fuzz](../tests/fuzz/README.md) |
| 当前进度（交接）与 A/T 执行、发布验收及延期方案 | [开发交接](development-status.md) · [唯一现行验收计划](acceptance-plan.md) |
| 发布前复用已完成的验收、按变更选择复测 | [发布验收复用清单](release-reuse.md) |
| v2.0.0 发布范围、A 线实证与后续设计提案 | [v2.0.0 技术复盘](release-v2.0.md) · [v2 后续路线](roadmap-v2.md) |
| 远端目录布局、独立检出和交接归档规范 | [远端布局](pulsegate-remote-plan.md#remote-layout) · [证据归档字段](pulsegate-remote-plan.md#remote-evidence) |
| Kubernetes 双副本静态部署、滚动更新与回退 | [P7.1 部署示例](../deploy/kubernetes/README.md) |
| 实际远端单机发布、回退与监控操作 | [Compose 发布手册](../deploy/compose/README.md) · [监控指南](../deploy/monitoring/README.md) |

## 实验报告

使用[压测工具](../benchmarks/README.md)时显式指定被测二进制，另建结果目录。核对完整正文与成功请求数后再比较吞吐和延迟。不同机器、不同代理路径的数字分开报告。

| 验证目标 | 证据 |
| --- | --- |
| v2.0 首轮候选、回退范围、Redmine 测试工单匿名回读 | [A0 验收基线](benchmarks/a0-acceptance-baseline.md) |
| A1 候选正确性、本地拥挤环境参考、ECS 同机代理基线及默认镜像独立冒烟 | [WSL 本地记录](benchmarks/a1-wsl-local-baseline.md) · [ECS 验收与 CI 镜像证据](benchmarks/a1-ecs-baseline.md) |
| A2 日志尾延迟、Redis 共享检查开销、默认挂起上限与受控故障 | [ECS 日志开销](benchmarks/a2-logging-cost.md) · [ECS Redis 开销](benchmarks/a2-redis-cost.md) |
| T0/T1 小响应延迟方向、T2 历史候选的正确性与响应大小取舍；后续 NODELAY+B16 合入及适用边界 | [T2 历史报告](benchmarks/t2-downstream-nodelay.md) · [PR #70](https://github.com/Yjjvae/pulsegate/pull/70) |
| T3.0 连接驻留、活跃请求边界和建连/熔断故障定位（有限结论） | [T3.0 容量摸底](benchmarks/t3-capacity-profile.md) |
| T3.1 保持 chunked 格式，仅改为分段写入，能否降低单位 CPU 成本？ | [4 核同机对照：未达到采用门槛](benchmarks/t31-scatter-gather.md) |
| T3.2 保留严格校验的 Content-Length 是否优于重新分块？ | [4 核同机对照：小响应目标达到，1 MiB CPU 目标未达](benchmarks/t32-content-length.md) |
| 下游 HTTPS 终止、TLS 1.2/1.3 协议正确性与长短连接性能成本 | [4 核同机 HTTPS 基线](benchmarks/https-termination-baseline.md) |
| P7.2 真实 Kubernetes 双节点容量与长空闲 stale TCP 修复（限定范围通过） | [P7.2 实证报告](benchmarks/p72-kubernetes-capacity.md) |
| P7.3 双节点共享 Redis 配额能否跨网关生命周期保持、Redis 不可达时如何处理 | [P7.3 正确性验收](benchmarks/p73-kubernetes-redis-quota.md) |
| 连接复用、排队和传输完整性 | [P0 故障基线](benchmarks/p0-proxy-baseline.md) · [P1 修复复测](benchmarks/p1-proxy-baseline.md) · [ECS 首轮回归](benchmarks/ecs-first-regression.md) |
| 删除缓存后上游请求数与吞吐 | [P2 代理对照](benchmarks/p2-proxy-baseline.md) |
| 大响应和慢客户端下的内存占用 | [P3 流式代理](benchmarks/p3-proxy-baseline.md) |
| 日志开销与连接池计时 | [P4 日志对照](benchmarks/p4-logging.md) · [P4 代理指标](benchmarks/p4-proxy-baseline.md) |
| 双实例能否共享同一配额，Redis 故障时如何降级 | [P5 双网关实验](benchmarks/p5-redis-quota.md) |

## 历史资料

- [历史重构计划](refactoring-plan.md)：P0–P5 原始设计取舍、模块处置与阶段验收条件。未实施的 P6/P7 完整延期方案仅见[现行验收计划](acceptance-plan.md#deferred-plans)，不作为当前工作清单。
- [D1–D4 远端历史记录](pulsegate-remote-plan.md)：早期 P0/P1 远端准备、D2 首里程碑、[D3 发布回退](pulsegate-remote-plan.md#d3)及 [D4](pulsegate-remote-plan.md#d4) 监控和 Redis 双网关演练。旧演练不等同当前版本/真实业务验收。
- [历史阶段回归与构建证据](development-status.md#regression-history)：开发交接中 P0–P5 的实际测试、复现、制品和范围记录，不视为现在的测试结果。

[早期工作日志](work-log.md)和 [v1.0.0 发布记录](release-v1.0.md)保留当时的命令、版本和验收范围。当前启动参数与功能边界以主线指南为准。

早期回环实验包括 [v0.2.0 单线程](benchmarks/v0.2.0-single-thread.md)、[v0.4.0 多线程](benchmarks/v0.4.0-worker-comparison.md)、[v0.9.3 健康检查](benchmarks/v0.9.3-healthz-baseline.md)和 [v1.0.0 候选版健康检查](benchmarks/v1.0.0-rc.1-healthz-baseline.md)。这些结果不能代表经过上游的代理吞吐。
