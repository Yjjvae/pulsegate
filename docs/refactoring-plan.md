# PulseGate 精简重构计划

初始基线为 `47244f3`。P0 至 P5 已合入主线；本文件保留其历史设计取舍、原始模块路径、计划编号及验收条件，不再作为当前待办或操作手册。阶段编号是原计划编号，不代表实际 GitHub PR 或已发布版本。未实施的 P6、P7 方案已迁至[现行 A/T 验收计划](acceptance-plan.md#deferred-plans)，不在两处重复维护。

当前进度以[开发交接](development-status.md)为准，A/T 后续工作以[验收计划](acceptance-plan.md)为准，运行行为和开发命令分别见[网关运行行为](gateway.md)、[开发指南](development.md)；跨环境目录/证据规范和历史演练见[远程开发与部署计划](pulsegate-remote-plan.md)。

## 交付目标与停止条件

当时优先验证两项改动：可解释和复现的连接池故障修复，以及有内存和尾延迟数据的流式代理，随后用双实例实验验证共享配额。下列计划表及勾选项均为 P0–P5 阶段原始交付边界，不代表现在尚有相同待办。

| 阶段 | 建议拆分 | 交付结果 | 依赖 |
|---|---|---|---|
| P0 | PR 01 | 可重跑的代理对照实验 | 当前代码 |
| P1 | PR 02–03 | 连接复用、排队、流式失败归因正确 | P0 |
| P2 | PR 04–06 | 一个启动入口，移出示例，删除响应缓存 | P1 |
| P3 | PR 07–08 | 有界流式响应与慢客户端实验 | P2 |
| P4 | PR 09–10 | 先 spdlog，后 prometheus-cpp，替换通用实现 | P3 |
| P5 | PR 11–12 | 可选 Redis + Lua，双实例共享限流 | P4 |
| P6 | 原计划 PR 13–14 | 未实施；[延期方案](acceptance-plan.md#p6-deferred) | 依赖及启动条件见延期方案 |
| P7 | 原计划独立部署变更 | 未实施；[延期方案](acceptance-plan.md#p7-deferred) | 依赖及启动条件见延期方案 |

当时发布范围见[变更记录](../CHANGELOG.md)。原计划未纳入 Kafka、MinIO、二级缓存，自动重试仅限 PR 08B 的一次故障转移，默认构建及单实例不要求 Redis、gRPC 服务或集群；当前实现边界见[网关运行行为](gateway.md)。后续 P6/P7 的启动条件及依赖由[现行计划](acceptance-plan.md#deferred-plans)维护。

## 目标架构与现状

以下是重构时期的目标示意，非实时更新的架构图；[网关请求路径](gateway.md#请求路径) 是当前实现说明。

```text
客户端 → Listener → Session / strand → HTTP 请求解析 → 全局限流 → Router
    → 路由限流 → [共享配额] → 上游选择与熔断准入
    → 独占连接租约 → 上游响应增量解析 → 等待下游写完 → 再读
                              ↓
                    判定连接归还或丢弃，记录事务结果

YAML → 校验 → 启动配置（日志及上游总/空闲池容量支持热更新，gRPC 属于 P6 设想）
日志 → spdlog → 标准流        指标 → prometheus-cpp → 现有 /metrics
```

保留当前全局本地限流在路由匹配前、路由限流在匹配后的语义。共享配额只用于显式配置的代理路由。健康探测、日志和配置更新不依赖 Redis。

## 模块处置清单

下表记录当时模块处置决定和原始源码路径（其中有已删除、已迁移或改写的文件），不用于定位当前源码或触发新迁移。原计划为同名头文件、实现、测试及构建目标一起迁移，优先沿用现有 core、runtime、net、http 四个库，不做全仓目录重排；当前入口见[网关运行行为](gateway.md)及实际 CMake/源码。

| 模块或文件 | 决定 | 边界 |
|---|---|---|
| src/runtime/asio_runtime.cpp、src/net/{listener,buffer,deadline,endpoint}.cpp | 保留 | 单 io_context、多 worker、每连接 strand、计时器代际保护 |
| src/http/{http_server,http_parser,http_request,http_response,headers}.cpp | 保留 | Session 生命周期、请求体上限、顺序流水线、优雅停机 |
| src/http/{reverse_proxy,http_response_parser,upstream_pool,upstream_connection}.cpp | 保留并重构 | P1 修正所有权和失败分类，P3 合并转发路径 |
| src/http/{health_checker,upstream_health,circuit_breaker}.cpp | 保留 | 主动探测、被动反馈、半开探测。Kubernetes 探针仅描述网关实例自身 |
| src/http/{router,rate_limiter}.cpp | 保留并减负 | 去掉缓存分支，保留分片本地桶与 key 上限。P5 仅增加共享配额检查 |
| app/pulsegate_main.cpp、src/http/config.cpp、include/pulsegate/http/config.h | 合并入口 | 保留 yaml-cpp、ConfigLoader、校验、ConfigManager 和快照，删除重复装配 |
| src/http/response_cache.cpp | 删除 | 同步移除配置、X-Cache、缓存指标、日志字段和专属测试，不迁移到 Redis |
| src/http/{file_service,static_file_handler}.cpp | 移出主程序 | 连同测试迁至可选 examples，取消主程序静态资源职责 |
| app/pulsegate_sync_main.cpp、src/net/sync_http_server.cpp | 移至 examples | 仅作同步基线，默认不构建 |
| src/http/observability.cpp | 分两次替换内部实现 | 保留调用边界、字段选择、业务埋点和脱敏，移除自研队列及指标编码器 |
| tools、tests、.github/workflows/ci.yml、Dockerfile、compose.yaml | 保留并更新 | 保留回环集成、Fuzz、Sanitizer、镜像冒烟和压测能力 |

## P0　固定复现方法

[本次实测报告与复现步骤](benchmarks/p0-proxy-baseline.md)

- [x] **PR 01** 保留 tools/benchmark.sh 的 /healthz 负载，另增 tools/benchmark_proxy.sh，记录提交、编译器、依赖版本、机器、进程布局、并发、响应大小与完整命令。P0 使用独立的 build/p0-release，迁移时已重建指向旧目录的 build/release。
- [x] 用 tools/mock_upstream.py 做功能复现。吞吐实验另选经直连验证有余量的上游，关闭逐请求打印、缓存、限流及访问日志。固定客户端到网关的 Keep-Alive，只切换网关到上游的连接策略。业务连接计数排除健康探测。
- [x] 留四组结果。直连上游、经代理短连接、经代理复用、慢上游。记录成功 RPS、P50/P99、502/503/504、响应不完整数、上游实际建连数、CPU 与峰值 RSS。初始建议 4 worker、100 并发、预热 5 秒、测量 15 秒、至少 3 轮。错误请求单列，不能用快速失败换吞吐。
- [x] 流式测试额外保存 4 KiB、256 KiB、1 MiB 响应下的峰值内存、首字节时间与正文校验。单独记录慢读组，不混入普通负载。

验收时从干净构建可重跑并得到逐轮数据。现有 docs/benchmarks/v1.0.0-rc.1-healthz-baseline.md 的 306,994 RPS 和 432 µs 只属于 WSL2 回环健康检查。P0 只增加实验工具，回退不涉及运行逻辑。

<a id="p1-historical"></a>

## P1　先把错误变成回归测试

以下为本地现有 1.0.0 二进制与 mock 的小样本复现，不能推算常规错误率。先在新构建上复核，用确定性测试代替固定 sleep。

| 场景 | 已观察到 | 修复后的验收条件 |
|---|---|---|
| 单端点，池容量 1，连续 4 次 GET，上游明确 close | 200、502、200、502 | 4 次完整 200，4 条业务连接。Keep-Alive 对照为 4 次 200、1 条业务连接 |
| 上游延迟 140 ms 后只发头即断，B 在 A 持有租约时排队 | A 正文不完整，B 约 1 秒后 503，没有抵达上游 | A 的租约丢弃后 B 能在获取期限内建连。让测试上游第二次正常应答，B 应成功 |
| 上游完整返回 503 | 客户端 503，日志 200，HTTP 指标 2xx | 记录 503 和 5xx，按配置判断熔断，传输完整性独立记录 |
| 上游发 200 头后断开 | 客户端正文不完整，指标记成功 | 记录已发 200 与上游截断，关闭下游，不补第二份响应，不复用上游 |

- [x] **PR 02** 在 http_response_parser.cpp 的 finishHeaders/reusable 处理 Connection 各字段中的 close、HTTP 版本、EOF 定界和完整消息边界。保留残留字节检查。覆盖固定长度、chunked、HEAD 以及显式关闭，禁止用自动重试掩盖问题。
- [x] 在 upstream_pool.cpp 将正常归还、显式丢弃和析构放弃的容量释放与唤醒收口到池 strand。停机后不发租约。用 tests/unit/upstream_pool_test.cpp 覆盖正常归还、析构放弃、超时与 stop 竞争，断言 FIFO、无重复完成、busy 最终归零。测试用可控事件让 B 确实入队。
- [x] PR 02 双 worker 回环验证显式关闭、复用对照和截断后排队请求成功。[失败复现与验收记录](development-status.md)
- [x] **PR 03** 在 reverse_proxy.cpp 分开表示已发送状态码、是否已发头、传输结局、连接可复用性。http_server.cpp 统一记日志和指标。区分上游失败、下游断开和本地拒绝，后两项不惩罚上游。每次获准的半开探测只结算一次。
- [x] 在 tests/integration/async_http_server_test.cpp 补齐完整 503、截断归因和发头前超时、发头后超时、下游取消，核对客户端、上游计数、日志、指标与熔断状态。

本地验证结果见[开发交接](development-status.md)和 [P1 复测报告](benchmarks/p1-proxy-baseline.md)。验收要求新测试在旧实现可重现、修复后通过，多 worker 下重复执行。两次变更独立回退。后续对照以 P1 的正确结果为准，P0 的失败数据仅作为故障证据。

## P2　先合并入口，再删除功能

- [x] **PR 04** 将 CLI 和 YAML 两套入口合到同一个 Config → 校验 → 装配流程。先补齐 YAML 对仍需保留的全局限流及 per_client 选项的支持。旧 --proxy-upstream 示例迁为 endpoints 和 path_prefix=/proxy/，保持路径不变。保留 --config、--check-config、--help、--version。检查模式不监听、不连接外部服务。
- [x] 先迁移 README、Docker、CI、压测工具和演示配置，再去掉重复参数。移除尚未接入运行路径的 pool_shards、output_high_water_bytes、output_low_water_bytes，更新两份示例 YAML、校验、staticChanges 和 tests/unit/config_test.cpp。遇到已删除的字段或参数要报具体路径和迁移提示，避免静默忽略。[迁移说明](config-migration.md)及[验证记录](development-status.md)。
- [x] **PR 05** 将同步服务器、静态文件处理与线程池移到 examples/。在根目录和 app、src、tests 的 CMakeLists 中调整目标，PULSEGATE_BUILD_EXAMPLES 默认 OFF。开启时单独构建示例及对应测试，Docker 默认构建不依赖 examples 目录。
- [x] **PR 06** 自外向内移除缓存。先清理 RouteConfig::cache、配置文件和路由注册，再删除 Router::route_caches_、cacheMetrics、RequestContext 的 buffer_response_for_cache/cache_status、日志及指标字段，最后删 ResponseCache 实现与专属测试。更新 tests/unit/{router,config,observability}_test.cpp 和集成测试。保留 HEAD 原有处理直到 P3 完成。

验收要求默认目标能启动两上游 Compose 演示，示例独立可编译，旧配置明确失败，原缓存路由迁移后每次都访问上游。将 CLI、静态路由、缓存、指标变化写入迁移说明，按破坏性变更发布。回退使用旧镜像和配套旧配置，三个 PR 可逆序撤回。

## P3　让普通代理响应的内存随窗口而非完整正文增长

- [x] **PR 07** http_response_parser.cpp 改为输出头部事件、可消费正文片段和结束事件，累计解码字节数独立用于上限校验。异步写期间保持片段所有权，不在悬空的 string_view 上恢复协程。
- [x] **PR 08** 在 reverse_proxy.cpp 合并 execute/forward 的重复解析、计时与错误处理。普通响应执行读一块、写完、再读。HEAD、204、304 按无正文语义单测，覆盖 1xx 后最终响应、分段 chunked、EOF、截断和残留数据。请求体仍有界完整读取，本轮不扩展上传协议。
- [x] 为慢下游写入设置可取消的期限，验证超时、主动断开与 SIGTERM 均释放租约。此阶段不增加额外写队列，也不宣称已实现高低水位控制。

[本地验收记录](benchmarks/p3-proxy-baseline.md)。验收要求完整正文校验一致，固定并发时内部峰值在途正文受读取窗口及帧开销约束。报告 RSS、P99 和首字节变化，区分内核缓冲与用户态内存。先保留旧解析适配器供 PR 07 过渡，必要时回退 PR 08 恢复旧消费者。

### P3 后续故障修复

- [x] **PR 08A** 为代理与主动健康探测增加可取消的 DNS 等待。系统解析阻塞期间验证单槽池再次分配、事务总期限、停机取消、探测超时和迟到回调。见[实验与复盘](incident-reviews.md#pr-08a)。
- [x] **PR 08B** 在停止上游到摘除之间连续请求。仅 GET、HEAD 在未开始下游响应且发生上游传输故障时，允许切换到不同的健康端点一次。两次尝试与池等待共享总期限，逐次结算健康、熔断与上游指标。见[故障转移复盘](incident-reviews.md#pr-08b)。

## P4　替换通用组件，保留业务语义

- [x] **PR 09，spdlog** 保留 AsyncLogger 接口，使用独立线程池，队满丢新并按请求计数。已验证字段、脱敏、热更新、慢输出和退出刷新。见[性能对照](benchmarks/p4-logging.md)及[技术复盘](incident-reviews.md#pr-09)。
- [x] **PR 10，prometheus-cpp** 保留现有 /metrics 路由，使用库的注册表和文本序列化，统一收口 Router 的限流指标。保留低基数标签和桶边界，接入实际排队增减，区分排队、TCP 建连、代理总耗时。仅新建连接记建连时间。见[指标映射](metrics.md)和[验证记录](benchmarks/p4-proxy-baseline.md)。
- [x] 每个依赖独立更新 cmake/Dependencies.cmake、目标链接、docs/dependencies.md、Docker 构建和运行库、CI。固定版本和来源，核对许可证。比较依赖引入前后的构建时间、镜像体积、成功吞吐和 P99。

验收时模拟慢日志输出、并发抓取、排队超时和优雅停机。队列与 gauge 能回落，日志与客户端状态一致。两次替换可分别撤回，不保留两套长期运行的后端。如果新增依赖收益有限，P5 仅依赖稳定的观测接口。

## P5　只为共享配额引入 Redis

- [x] **PR 11** 保留 RateLimiter::check 的同步本地检查，在 Router::handle 路由限流通过后、获取上游连接前增加可选异步检查。首版仅按稳定路由 ID 共享配额。配置包括开关、速率、突发量、超时、故障策略。未启用时不建连接，未编入支持却显式启用时拒绝启动。
- [x] **PR 12** 先验证异步客户端与现有 Boost、CMake、取消机制是否兼容，再固定依赖。Lua 单次原子完成补充、扣减、重试时间和过期设置，使用一致的时间来源。限制挂起请求数，超时后不盲目重放扣减。配额耗尽返回 429 与 Retry-After，依赖异常按路由降级为本地保护或返回 503，独立计数。
- [x] 在 Compose 增加可选双网关和 Redis 环境，固定总负载交替访问两个实例。以同一桶的初始突发量 B、速率 R、实测区间 T 验证成功数不超过 B + R×T，另验充足负载下确实能用完配额。排除本地限流干扰，记录 Lua 调用耗时、错误、降级与恢复。
- [x] 对比关闭共享限流、正常共享、Redis 慢响应、断开与恢复。检查健康接口和其他路由仍可用，退出后无悬挂协程。报告降级期间不保证严格全局配额。

双实例验证见[共享配额实验](benchmarks/p5-redis-quota.md)。当时提出的关闭共享策略并按当前配置能力重启，只能作为明确的停用共享配额降级方案，仅保障本地额度；不是兼容 Redis 制品的发布回退。当前依赖共享配额的发布回退按 [A3](acceptance-plan.md) 验收。原方案未引入 Redis 二级缓存、批量令牌预取或额外消息队列。

## P6　可选的动态配置控制面

延期提案与验收条件（原计划 PR 13–14）统一维护于[现行 A/T 计划的 P6](acceptance-plan.md#p6-deferred)。

## P7　可选的部署验证

延期提案与验收条件统一维护于[现行 A/T 计划的 P7](acceptance-plan.md#p7-deferred)。

## 每阶段合并检查

历史阶段要求每次合并附变更范围、测试结果、配置迁移、可回退提交及对应配置。当前通用合并要求统一按 [贡献约定](../CONTRIBUTING.md)、[项目开发约定](../AGENTS.md) 和 [开发指南](development.md) 执行；使用当前构建/测试命令及 `--no-tests=error`，不把当时的 `build/refactor-debug` 示例当作新的待办或通过证据。涉及解析器时保留请求 [Fuzz](../tests/fuzz/README.md) 和响应解析器边界测试的原验收意图；涉及异步生命周期时按开发指南分别运行 ASan/UBSan、TSan。原阶段曾要求 P1、P3、P4、P5 同一负载复测，记录异常样本、误差、路径、版本、并发与环境；现行性能对照（P5 附加开销单独验证）和发布门禁按[验收计划](acceptance-plan.md)，不再维护第二份检查表。

原计划用户可见变化需更新 README、CHANGELOG 和请求路径说明；演示建议为展示自研解析器，按响应头的 X-Request-Id 对照日志，并将连接池复现、流式内存曲线与双实例限流整理成独立案例。这是设计阶段的交付意图，不是尚未完成的发布门槛。实际故障证据与当前演示入口分别见[故障复盘](incident-reviews.md)、[文档索引](README.md)及各实验报告。当前用户可见行为和兼容性以[网关运行行为](gateway.md#请求路径)、[变更记录](../CHANGELOG.md)为准。
