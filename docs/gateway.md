# 网关运行行为

[快速启动](../README.md)使用默认网关程序。下文的默认值来自程序内置配置，示例 YAML 可以覆盖它们。所有命令从仓库根目录运行。

## 请求路径

```text
客户端 → Listener → HTTP Session → 请求解析 → 全局限流 → 路由匹配
                                                        ├─ 本地处理
                                                        └─ 代理路由
代理路由 → 路由限流 → 可选共享限流 → 并发准入 → 端点选择与熔断检查
        → 申请连接租约 → 转发请求 → 逐块读取上游并写入下游 → 归还或丢弃连接
```

[运行时](../src/runtime/asio_runtime.cpp)让多个 worker 共享一个 `io_context`。每条 [Session](../src/http/http_server.cpp) 用自己的 strand 串行处理连接状态，各端点的[连接池](../src/http/upstream_pool.cpp)用独立 strand 管理租约和等待队列。路由和代理事务分别见 [Router](../src/http/router.cpp) 和 [ReverseProxy](../src/http/reverse_proxy.cpp)。
池 strand 与每条上游 TCP 连接的 strand 都从裸 `io_context` executor 创建，互不嵌套。连接自己的 strand 启动、完成和取消 socket 操作，完成后回到原下游 Session executor；代理状态、解析器、计时器与下游写入不迁移。连接池的容量、空闲连接与租约规则不因此改变。

复用上游连接时，在其 owner strand 上发送首批请求字节之前执行一次非阻塞、非消费式 TCP 探测。已被对端关闭、重置或出现异常空闲数据的 socket 不再复用；原独占租约在同一请求总时限内建立新 TCP 连接，仍沿用原连接记录的生命周期和复用次数上限。此时尚未提交请求字节，因此不视为重放请求或后端故障。探测与实际写入之间仍可能发生对端关闭；开始发送后的真实异常按原故障切换与熔断规则处理，不新增同端点重试。

## 代理与响应边界

代理会移除 hop-by-hop Header，并重建 `Host`、`X-Forwarded-For`、`X-Forwarded-Proto` 与
`X-Request-Id`。收到最终响应头后，严格合法的普通定长响应保留 Content-Length；其他适用的普通响应使用 chunked 编码逐块写出。代理默认每次最多读取 16 KiB，写完当前帧才继续读。上游单个 chunk 可以跨多次读取，累计解码仍受正文上限约束。HEAD、204、304 只写响应头。

请求方向支持合法的 HTTP/1.1 chunked 与定长请求。小定长请求仍走缓冲路径；分块、大定长或带合法 `Expect: 100-continue` 的请求先校验头并准入，再逐片读写代理正文，最大正文仍受配置限制。本地处理器仍在大小限制内缓冲正文。非法定界（含 CL/TE 冲突）、超限或截断不会当作完整消息复用；合法 trailer 校验后丢弃。流式代理不自动重放已开始的请求；上传未完成时，上游已经接收的前缀可能产生副作用。当前实现不是请求与响应同时全双工传输。

`upstreams[].downstream_write_timeout_ms` 限制单次下游写入，须为正整数，默认 5000 毫秒，
修改后重启生效。单次写入和事务总期限任一在写入期间到期，网关取消写入、丢弃上游连接并记录
`downstream_timeout`，不计入上游健康和熔断失败。响应已开始时直接关闭流，客户端可能收到不完整的 200。

每个上游端点都有一个 strand-owned 连接池：请求先异步取得独占 Lease；只有完整解析响应、上游
没有声明 `Connection: close`、没有残留字节且没有超时/取消时，连接才会归还。默认主动探测
`/healthz`，2 秒一轮；连续 3 次失败会摘除端点，连续 2 次成功会恢复。Health Probe 使用独立连接，
不会占用业务池。主程序使用默认 [HealthCheckConfig](../include/pulsegate/http/health_checker.h)，探测请求 Host 为端点主机名或 IP（不含端口），当前 YAML 不提供探测路径配置。应用原生健康路径不是 `/healthz` 时，需在应用端提供经验证的等价探测别名；逐实例验证停机后该探测不可达，并另行核对真实业务和数据可用性，不能使用网关自身的本地健康接口替代。WebSocket Upgrade 尚未实现。

GET 和 HEAD 在开始写下游响应头之前，如果遇到 DNS 或建连失败、上游超时或提前断流，
网关最多再尝试一个不同的健康端点。两次尝试共享一个总期限（默认 10 秒），包括等待连接池。
每次尝试独立更新上游指标、健康状态和熔断器。访问日志记录最终选中的端点与请求结果。
流式上传（即使 GET/HEAD 带正文）、POST、完整 HTTP 错误响应、协议解析错误和池过载均不触发切换。
GET 或 HEAD 如果会修改业务状态，重复执行有风险。详见[故障转移复盘](incident-reviews.md#pr-08b)。

业务请求的 DNS 期限默认为 2 秒，主动探测的总期限默认为 500 毫秒。解析未完成时，
前者可返回 504，后者记一次探测失败。已进入系统解析器的调用可能继续占用后台线程，
迟到结果会被忽略。没有可用备用端点、重试失败或总期限耗尽时，客户端仍可能收到 502 或 504。见[故障复盘](incident-reviews.md#pr-08a)。

<a id="public-authority"></a>

### 对外 HTTP authority（可选）

同一应用有多个上游实例、需要用应用生成的绝对重定向时，可为该上游组显式配置唯一的对外地址：

```yaml
upstreams:
  - name: app
    endpoints: ["app-a:3000", "app-b:3000"]
    public_authority: "gateway.example:8080"
routes:
  - path_prefix: /
    upstream: app
```

该组要求 origin-form 路径形态（以 `/` 开头、不含未编码的 `#` 或反斜线），
并提供唯一、与配置规范化后相同的 `Host`。不匹配、缺失、重复或无效时返回 400，不选择端点、建连或计为上游失败。
路由和限流仍按原有顺序执行。其他路由不受此组匹配策略影响；HTTP/1.1 全局拒绝缺失、空白
或重复 Host（HTTP/1.0 未配置此组时仍可省略 Host）。

配置及匹配采用 ASCII DNS 名（包括 IDNA A-label）、严格 IPv4 或带方括号的 IPv6，
可带 1–65535 的十进制端口。DNS 大小写不敏感，IPv6 规范化，显式 HTTP 默认端口 80
与省略端口等价；非默认端口需匹配。不接受尾随 DNS 点、空标签、模糊数字地址写法、
非规范前导零端口、IPv6 zone ID、userinfo、scheme、路径、编码空白或其他 URI 后缀。
当前网关仅提供 HTTP，本字段不是 TLS 终止或任意代理链信任配置，变更须重启。

上游 `Host` 仍指向实际选中的端点；配置成功后只重建一个可信 `X-Forwarded-Host`，
值来自配置而非客户端任意转发头。未配置时不生成该字段，维持默认的端点 Host。
两种模式都剥离来客的 `Forwarded`、`X-Forwarded-Host`、`X-Forwarded-Port`、
`X-Forwarded-Ssl`、`X-Forwarded-Scheme`、`X-Forwarded-Protocol`，并按原策略重建
`X-Forwarded-For`、`X-Forwarded-Proto`（HTTP）和 `X-Request-Id`。
上述固定字段的连字符/下划线混写也剥离，以防 CGI/Rack 风格服务端将它们映射成同一环境变量。
这是防止客户端伪造对外地址/协议的边界，不代表支持信任入站代理声明。其余应用私有头
（包括不属于这组固定字段的下划线头）仍按原 hop-by-hop 规则处理。不会重写应用响应的
`Location`，也不修改独立健康探测的 Host；应用须实际使用可信的转发头生成对外 URL。

### 验证连接复用

手工验证连接复用时，将[本地示例](../config/pulsegate.example.yaml)复制为 `config/pulsegate.local.yaml`，仅保留 `127.0.0.1:9001` 端点。
用 `python3 tools/mock_upstream.py --port 9001 --name upstream-a --keep-alive` 启动上游，
通过 `--config config/pulsegate.local.yaml` 启动网关。连续访问 `/proxy/one` 和 `/proxy/two`，
核对上游两条业务请求的 `connection=N` 相同。健康检查单独建连。

## 本地限流与过载保护

顶层 `global_rate_limit` 在路由匹配前生效，`routes[].rate_limit` 在命中路由后、连接上游前生效。
两处都需要正的有限值 `requests_per_second` 和 `burst`。`per_client` 默认关闭，开启时按 TCP 对端 IP 分桶，
不信任客户端传入的 `X-Forwarded-For`。

超额请求返回 `429 Too Many Requests` 和向上取整的 `Retry-After` 秒数。`/metrics`
额外输出 `pulsegate_rate_limit_requests_total`，仅以 `scope`（global/route）和
`outcome`（allowed/rejected/key_capacity）聚合，绝不把 IP 用作标签。

本地配置中，`/api/version` 优先由内置路由处理。其余匹配 `/api/` 或 `/proxy/` 的获准请求由代理转发。网关不再保存响应供后续请求使用。
旧配置请删除整个 `routes[].cache` 块。网关过滤响应中的 `X-Cache`，保留 `Cache-Control` 等标准字段。
详见[配置与监控迁移](config-migration.md#pr-06-移除响应缓存)。

每个上游组的代理在申请连接前检查活动事务数。达到该组默认的 1024 个活动代理事务时，立即返回
`503 Service Unavailable` 与 `Retry-After: 1`，不会继续积压协程或创建连接。每个上游端点另有独立
熔断器：默认连续 3 个**上游**失败（连接、超时、协议错误，或启用了默认策略的 5xx）会进入 Open，
持续 5 秒；Open 期间不会访问该端点，冷却后只允许 1 个 Half-Open 探测。成功探测恢复 Closed，失败
探测重新开始冷却。客户端断开、服务器停机、路由限流与池准入失败不计为上游失败。连接池已限制每端点
连接数和 waiter 数；流式代理每次仅在下游上一块写完后读取下一块上游数据，因此慢下游不会形成无界待写
队列。端点总连接上限为 `max_connections_per_endpoint`（默认 16），空闲连接上限为
`max_idle_connections_per_endpoint`（缺省为总连接上限与 8 中较小值）。显式值必须为正整数且不超过总连接上限。

## YAML 配置

`--config FILE` 启动服务，`--check-config FILE` 只加载和校验同一份配置，不绑定端口，也不探测上游。
检查成功不代表端口可用或上游可达。参见[本地示例](../config/pulsegate.example.yaml)和[容器示例](../config/pulsegate.docker.yaml)。

收到 `SIGHUP` 时，配置管理器在专用线程读取并校验候选配置，可热更新日志设置以及每个上游组的
`max_connections_per_endpoint`、`max_idle_connections_per_endpoint`。两项容量在每个端点的池 strand
一起生效；已有端点池不重建，未创建的池使用新容量。缩容裁减超额空闲连接，已借出的连接不强制中断，
归还后逐步降至新上限；增容可唤醒现有等待者，不重置其等待期限。
所有涉及的池确认应用后才发布配置快照并记录成功。更新期间不同端点可能先后应用，不是全局瞬时切换。
监听地址、线程数、Session 限制、全局限流、其他上游设置和路由变化仍需重启；候选校验失败或包含需重启的变化时，
整份候选不应用。运行时应用期间若发生无法恢复的资源异常（例如内存分配失败），进程停止而不宣称可回滚的成功热更新。

### 共享路由限流

默认构建无需 Redis。用 `-DPULSEGATE_ENABLE_REDIS=ON` 编译后，在[配置](../config/pulsegate.redis.yaml)里指定 `redis.host` 并逐路由打开 `shared_rate_limit.enabled`。未编入支持时显式启用会被拒绝。关闭时不连 Redis。修改这些字段后需重启。

`redis.port` 默认 6379，`max_pending` 默认每个进程 64 个在途检查，满时立即走故障策略。键由 `key_prefix`（默认 `pulsegate:quota:`）与路由名拼接。共享同一桶的实例必须使用相同前缀、路径和额度参数。速率和容量上限均为 10⁹，空桶补满时间至多 365 天。

只适用于隔离网络中的单 Redis 服务，当前不支持 TLS、认证或集群重定向。每次检查使用独立 TCP 连接。见[双实例实验与故障降级](benchmarks/p5-redis-quota.md)。

| 字段 | 默认值 | 含义 |
| --- | --- | --- |
| `enabled` | false | 是否启用异步配额检查 |
| `requests_per_second` | 1 | 每秒补充的令牌数，必须为有限正数 |
| `burst` | 1 | 令牌桶容量，至少为 1 |
| `timeout_ms` | 50 | 单次检查期限，允许 1 至 86400000 毫秒 |
| `failure_policy` | reject | 后端异常或超时时，reject 返回 503，local 沿用已通过的路由本地限流，要求已配置 `rate_limit` |

路由层支持注入异步检查。全局和路由本地限流通过后，按稳定路由名（配置路由使用 `config:<path_prefix>`）检查共享额度，再调用代理。明确拒绝时返回 429 和向上取整的 `Retry-After`，不会触发降级。共享检查失败不退回本地令牌，也不重放扣减。降级期间各实例独立保护，不能保证全局配额。即使为所有相关路由设置本地限流后关闭 `shared_rate_limit.enabled` 并重启，也只是取消共享保证的明确降级，不等价于成功回退依赖共享配额的业务。未包含共享配额的 P4 版本不得作为这类业务的兼容回退目标；实际发布须另行验证启用 Redis 的健康制品、配套配置和共享桶状态，见[共享配额发布与回退验收](acceptance-plan.md)。

## 优雅停机

收到 `SIGINT` 或 `SIGTERM` 后，PulseGate 进入 draining：先停止监听新连接，`/readyz` 改为
`503 Service Unavailable`，既有 Keep-Alive 连接不会接收下一条请求；正在执行的 HTTP/代理事务则可在
grace period 内完成。通过 `server.graceful_shutdown_ms` 设置排空时间，默认 15 秒。

超过 grace period 仍未完成时，Server 会取消剩余 Session；这会级联取消其代理 Resolver、池 waiter 和
上游 socket。注册表清空后才释放 `AsioRuntime` 的 work guard，让 `io_context` 自然退出，而不是提前调用
`io_context.stop()`。

可在空闲的 8080 端口上验证正常停机。

```bash
./build/debug/app/pulsegate --config config/pulsegate.example.yaml &
server_pid=$!
curl --noproxy '*' --retry 5 --retry-connrefused --fail http://127.0.0.1:8080/readyz
kill -TERM "$server_pid"
wait "$server_pid"
echo "$?" # 预期 0
```

若要观察 deadline 的强制取消，可在配置中将 `graceful_shutdown_ms` 调小，并让上游响应延迟更久。

## 日志与可观测性

默认在请求完成时记录 access log。日志只保留请求 ID、方法、**不含 Query 的路径**、状态码、耗时、
输入/输出字节数、选定的上游和传输结果 `outcome`；不会记录 Authorization、Cookie 或请求 Body。请求耗时使用
`steady_clock`。`AsyncLogger` 按提交时的配置生成 JSON 或 `text`，由 spdlog 专用线程写出，队列默认最多 4096 条；
队满时直接丢弃新日志，不阻塞 `io_context`，并增加 `pulsegate_logs_dropped_total`。SIGHUP 成功发布新的
logging 快照后，新提交的日志使用新级别和格式，已入队的日志保持原格式。正常退出会等待写出队列内的日志，输出端持续阻塞可能延迟退出。

`/metrics` 通过 prometheus-cpp core 输出 Prometheus 文本，不新增监听端口。连接池实际排队、TCP 新建连接和一次完整代理调用分别计时。复用连接不会增加建连样本，故障切换也只记一次代理总耗时。升级前请核对[指标映射和 PromQL 示例](metrics.md)，尤其是同名建连耗时指标的口径变化。

指标标签只使用方法、状态类别、路由名、配置的上游端点和有限枚举。请求 ID、客户端地址、限流键与完整 URL 不进入标签。

`pulsegate_proxy_body_frame_bytes` 统计当前等待写完的代理正文帧总字节数，
`pulsegate_proxy_body_frame_peak_bytes` 记录进程启动以来的峰值。两个值都包含分块编码开销，
不含响应头、结束帧、读缓冲或内核套接字缓冲。实测见 [P3 报告](benchmarks/p3-proxy-baseline.md)。
