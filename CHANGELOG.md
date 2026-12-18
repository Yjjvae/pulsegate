# Changelog

本项目遵循 [Keep a Changelog](https://keepachangelog.com/zh-CN/1.1.0/) 的结构，并使用
[Semantic Versioning](https://semver.org/lang/zh-CN/) 管理版本。只有通过发布清单的 tag 才是正式发布。

## [Unreleased]

### Added

- 路由支持注入异步共享配额检查。新增 `routes[].shared_rate_limit`，默认关闭。可选编译 Redis + Lua 共享令牌桶，支持超时、挂起上限、本地降级与独立指标。新增双网关 Compose 验证。

### Fixed

- 访问日志在提交时移除查询参数并固定格式，热更新不会改变排队中的记录。

- GET 和 HEAD 在写下游响应头前遇到上游传输故障时，最多切换一次健康端点。两次尝试与连接池排队共用总期限。
- 上游名称解析阻塞时，代理请求和主动健康探测可按各自期限结束等待。迟到的解析结果不会触发建连或重复结算。

### Changed

- P4 使用 prometheus-cpp core 输出 `/metrics`。修正等待人数和 TCP 建连耗时，增加连接池排队与代理总耗时直方图。限流指标按决策累计。标签顺序可能变化，详见[迁移说明](docs/metrics.md)。

- P3 统一普通代理与 HEAD 的响应路径，按窗口消费正文。HEAD、204、304 不再写出分块结束帧。新增下游写入期限 `downstream_write_timeout_ms`（默认 5000 毫秒）以及当前和峰值正文帧字节指标，详见 [代理说明](README.md)。
- P2 统一 YAML 配置入口，同步服务器和静态组件改为可选示例。升级前请按[迁移说明](docs/config-migration.md)检查旧参数与配置。

### Removed

- 移除网关响应缓存、`routes[].cache`、`X-Cache`、缓存日志字段及两组缓存指标。旧缓存配置将导致校验失败。

## [1.0.0] - 2026-08-19

这是首个稳定 `v1.0.0` 发布。发布前验收、性能基线和回滚策略见
[v1.0 发布准备](docs/release-v1.0.md)。

### Added

- 基于 Boost.Asio coroutine 的 HTTP/1.1 网关：路由、静态文件、反向代理、轮询负载均衡、健康检查和上游连接池；
- 全局/路由限流、响应缓存、熔断器、代理并发与连接池排队上限；
- YAML 配置、受控的日志热更新、异步日志、Prometheus 指标，以及优雅停机；
- CMake Presets、GoogleTest/CTest、Parser fuzz、GCC/Clang/ASan/UBSan/TSan、clang-format、clang-tidy；
- 多阶段 Docker 镜像和 Docker Compose 多上游演示；
- 可复现的 `/healthz` Release 性能基线脚本和环境记录。

### Changed

- CMake 项目、二进制和 `/api/version` 统一为 `1.0.0`；
- yaml-cpp 公开头文件以系统包含目录处理，保持项目自身的严格 `-Werror` 质量门禁。

### Fixed

- 顶层受保护协程不再通过带捕获的临时 coroutine lambda 启动，避免异步恢复时访问已销毁捕获导致的
  `stack-use-after-return`。
- 文件线程池读取会持有回调执行器的 work guard，避免 `io_context` 退出后仍向其投递回调的 TSan 数据竞争。

### Known limitations

- 不支持 TLS、WebSocket Upgrade、chunked 请求体与自动上游重试；
- 配置热更新仅支持 logging 元数据，监听地址、线程数、路由和上游变更需要重启；
- 性能报告是同机 loopback 基线，不是生产 SLO 或跨机器承诺。

## [0.8.2] - 2026-08-11

- `v1.0.0` 之前最近的正式发布标签。
