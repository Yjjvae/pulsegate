# Changelog

本项目遵循 [Keep a Changelog](https://keepachangelog.com/zh-CN/1.1.0/) 的结构，并使用
[Semantic Versioning](https://semver.org/lang/zh-CN/) 管理版本。只有通过发布清单的 tag 才是正式发布。

## [Unreleased]

以下变更已进入 `main`，尚未发布新版本。构建版本字符串为 `2.0.0`；正式发布须通过发布清单并标记对应提交，请用 Git 提交区分未发布构建与正式标签。

### Removed

- **升级前必须迁移配置。** 网关移除旧的监听、代理、限流和静态目录等命令行参数，统一使用 YAML。旧的水位、分片字段会导致校验失败。同步服务器和静态文件组件移入可选示例。见[配置与构建迁移](docs/config-migration.md)。
- 移除响应缓存、`routes[].cache`、`X-Cache`、缓存日志字段和缓存指标。即使旧配置显式关闭缓存，也要删除整个配置块。每个获准的代理请求都会尝试访问上游。

### Added

- 支持 `--check-config FILE` 离线校验配置，支持在 YAML 中设置全局限流和按客户端 IP 分桶。
- 新增可选的 [Redis + Lua 共享路由配额](docs/gateway.md#共享路由限流)。默认构建无需 Redis。启用后可限制在途检查数、设置超时，并选择本地降级或返回 503。提供[双实例实验](docs/benchmarks/p5-redis-quota.md)。
- 新增下游单次写入期限 `downstream_write_timeout_ms`，默认 5000 毫秒。新增代理在途正文帧字节数和峰值指标。

- 新增可选的 `upstreams[].public_authority`，在核对请求 Host 后生成可信的对外
  `X-Forwarded-Host`；上游 Host 仍保持所选端点。见[对外 HTTP authority](docs/gateway.md#public-authority)。

### Security

- 不再透传不可信的入站 `Forwarded`、`X-Forwarded-Host`、`X-Forwarded-Port`、
  `X-Forwarded-Ssl`、`X-Forwarded-Scheme`、`X-Forwarded-Protocol`。未配置
  `public_authority` 时也适用。对这组头及原有可信的 XFF、XFP、Request ID，也剥离客户端的
  连字符/下划线混写，避免 CGI 风格服务端将它们解释为同一字段。其余应用私有头不受此变更影响。
- HTTP/1.1 拒绝空白或重复 Host，重复 Host 在 HTTP/1.0 也拒绝。

### Changed

- 上游响应按窗口增量解码，下游写完当前帧再读下一块，单个大 chunk 可以分多次消费。见[慢客户端实验](docs/benchmarks/p3-proxy-baseline.md)。
- GET 和 HEAD 在下游尚未发头且遇到可恢复的上游传输故障时，最多切换一次健康端点。连接池排队与两次尝试共享总期限。见[故障转移边界](docs/gateway.md#代理与响应边界)。
- 访问日志改用 spdlog 有界异步队列。日志入队前移除查询串并确定格式，配置重载只影响后续提交的日志。
- `/metrics` 改用 prometheus-cpp core。新增连接池等待和代理总耗时直方图，TCP 计时只包含新建连接。升级时请核对[指标口径和查询](docs/metrics.md)。

### Fixed

- 修复已关闭连接再次入池、丢弃租约后等待者未及时唤醒和停机期间回调重复完成的问题。见[连接池复盘](docs/incident-reviews.md)。
- 修正 HTTP 状态与传输结果的归因。完整的 503 和发头后截断的 200 分别记录，避免错误归责。HEAD、204、304 不再写出分块结束帧。
- 修复 DNS 解析阻塞和慢下游写入导致请求超时后仍占用连接的问题。迟到的解析结果不会触发建连或重复结算。

## [1.0.0] - 2026-08-19

这是首个稳定 `v1.0.0` 发布。发布前验收、性能基线和回滚策略见
[v1.0 发布记录](docs/release-v1.0.md)。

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
