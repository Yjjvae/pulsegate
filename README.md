# PulseGate

PulseGate 是一个用 C++20 和 Boost.Asio 逐步实现的 HTTP 网关学习项目。

开发分支的配置和构建变化见 [P2 迁移说明](docs/config-migration.md)。当前稳定版本为 `1.0.0`；正式 `v1.0.0`
的验收范围和发布/回滚步骤见
[v1.0 发布准备](docs/release-v1.0.md)。主程序使用一个 `io_context` 和可配置数量的工作线程；每条
Session 仍有自己的 strand，因此并发不会让单条连接的状态并行修改。

完整教学见 [PROJECT_TUTORIAL.md](PROJECT_TUTORIAL.md)。

按日期记录的实际推进过程见 [docs/work-log.md](docs/work-log.md)。

从零启动 Docker Compose 演示环境见 [docs/docker-quickstart.md](docs/docker-quickstart.md)。

## 当前能力

- target-based CMake 工程；
- GCC/Clang 高等级编译警告；
- Boost.Asio 与 header-only Boost.System 依赖边界；
- 可选示例包含同步 TCP 基线和使用有界线程池的静态文件处理器；
- 带读写下标和绝对上限的 Asio-friendly 字节 Buffer；
- 支持分段输入、`Content-Length`、Keep-Alive 与顺序 Pipelining 的 HTTP/1.1 解析器；
- 安全 Header 处理、响应序列化，以及 400、405、413、431、501 错误映射；
- 单线程 C++20 Coroutine Listener/Session，慢客户端不会阻塞其他连接；
- generation-safe `steady_timer` Deadline，以及 Header、Body 和 Keep-Alive 空闲超时；
- 带唯一 `StopReason` 的 Session 状态机、连接注册表、连接上限，以及带 deadline 的优雅 drain；
- `AsioRuntime` 管理一个 `io_context`、work guard 与可配置的 `std::jthread` worker；
- Session strand 串行化单连接状态；不同连接可由不同 worker 并行推进；
- coroutine Router：精确/前缀匹配、405 Allow、请求 ID、异常到 500 的统一边界；
- `/livez`、`/readyz`、`/metrics`、`/api/version`、`POST /echo`；
- `async_resolve` / `async_connect` 协程代理、Round Robin 上游选择和结构化 502/503/504 映射；
- 上游响应 Parser（Content-Length、chunked、1xx、EOF 边界与上限），以及受控 chunked 下游流式写入；
- Token Bucket 全局/路由限流：支持按客户端 IP 分桶、分片 TTL 清理、最大 key 数、429/Retry-After 与聚合拒绝指标；
- 每端点 Closed/Open/Half-Open 熔断器：连续上游失败后快速拒绝，冷却后限制探测请求；
- 代理全局 in-flight 上限、连接池 waiter 上限与显式 503/Retry-After 过载反馈；
- 集中管理依赖：系统 Boost 1.83+、固定 commit 的 yaml-cpp、hash 校验的 GoogleTest，以及许可证/升级流程；
- 有界异步 JSON/text access log、日志丢弃计数，以及低基数 Prometheus `/metrics`；
- GoogleTest + CTest，命令行集成测试使用 Python 3 标准库；
- HTTP Parser 的 Clang libFuzzer 目标、语料目录和最小化崩溃回归流程；
- Debug、Release、ASan/UBSan、TSan 独立预设；
- clang-format、clang-tidy、Boost.Asio handler tracking 与 GitHub 协作模板；
- GitHub Actions：GCC/Clang、ASan/UBSan、定期 TSan、格式化、静态分析与 Docker Compose 冒烟测试。

## 环境要求

- Linux；
- CMake 3.24+；
- 支持 C++20 的 GCC 12+ 或 Clang 16+；
- Boost 1.83+ 头文件（Asio 与 System）；
- Make 或 Ninja；
- Git。

首次 Debug/ASan/TSan 配置会从官方仓库下载固定的 yaml-cpp 0.8.0 commit 和
GoogleTest 1.17.0（SHA-256 校验）源码；之后复用对应构建目录中的依赖。Boost 则使用系统提供的
1.83+ 头文件。完整依赖清单、许可证和升级规则见 [docs/dependencies.md](docs/dependencies.md)。

Ubuntu 24.04 的基础依赖示例：

```bash
sudo apt update
sudo apt install -y build-essential cmake ninja-build \
  libboost-dev git
```

## 构建与测试

预设没有硬编码生成器：安装 Ninja 的环境可以设置
`CMAKE_GENERATOR=Ninja`，否则 CMake 会使用本机默认生成器。

```bash
cmake --preset debug
cmake --build --preset debug
ctest --preset debug

./build/debug/app/pulsegate --version
./build/debug/app/pulsegate --help
```

开发版启动前先检查 YAML 配置。旧命令和字段的对应关系见[配置迁移说明](docs/config-migration.md)。

```bash
./build/debug/app/pulsegate --check-config config/pulsegate.example.yaml
./build/debug/app/pulsegate --config config/pulsegate.example.yaml
```

另开一个终端验证健康检查：

```bash
curl --noproxy '*' --include http://127.0.0.1:8080/healthz
```

预期 Body 为 `ok`。当前支持 HTTP/1.0、HTTP/1.1、`Content-Length`、Keep-Alive 和
顺序处理的 Pipelining；慢 Header、慢 Body 和空闲 Keep-Alive 会按期限关闭。
暂不支持 chunked 请求。通过 `server.io_threads` 设置 worker 数量。

本地示例将 `/proxy/` 前缀转发到两个上游，保留路径和查询串。可在单独终端分别启动两个 mock，再运行上面的网关命令。

```bash
python3 tools/mock_upstream.py --port 9001 --name upstream-a
python3 tools/mock_upstream.py --port 9002 --name upstream-b --chunked
curl --noproxy '*' --include http://127.0.0.1:8080/proxy/demo
```

代理会移除 hop-by-hop Header，并重建 `Host`、`X-Forwarded-For`、`X-Forwarded-Proto` 与
`X-Request-Id`。收到最终响应头后，普通响应以 chunked 编码逐块写出。代理每次最多读取
8 KiB，写完当前帧才继续读。上游单个 chunk 可以跨多次读取，累计解码仍受正文上限约束。
HEAD、204、304 只写响应头。请求正文仍在大小限制内完整读入后才转发。

`upstreams[].downstream_write_timeout_ms` 限制单次下游写入，须为正整数，默认 5000 毫秒，
修改后重启生效。单次写入和事务总期限任一在写入期间到期，网关取消写入、丢弃上游连接并记录
`downstream_timeout`，不计入上游健康和熔断失败。响应已开始时直接关闭流，客户端可能收到不完整的 200。

每个上游端点都有一个 strand-owned 连接池：请求先异步取得独占 Lease；只有完整解析响应、上游
没有声明 `Connection: close`、没有残留字节且没有超时/取消时，连接才会归还。默认主动探测
`/healthz`，2 秒一轮；连续 3 次失败会摘除端点，连续 2 次成功会恢复。Health Probe 使用独立连接，
不会占用业务池。WebSocket Upgrade 和请求 chunked 尚未实现。

GET 和 HEAD 在开始写下游响应头之前，如果遇到 DNS 或建连失败、上游超时或提前断流，
网关最多再尝试一个不同的健康端点。两次尝试共享一个总期限（默认 10 秒），包括等待连接池。
每次尝试独立更新上游指标、健康状态和熔断器。访问日志记录最终选中的端点与请求结果。
POST、完整 HTTP 错误响应、协议解析错误和池过载均不触发切换。
GET 或 HEAD 如果会修改业务状态，重复执行有风险。详见[故障转移复盘](docs/incident-reviews.md#pr-08b)。

业务请求的 DNS 期限默认为 2 秒，主动探测的总期限默认为 500 毫秒。解析未完成时，
前者可返回 504，后者记一次探测失败。已进入系统解析器的调用可能继续占用后台线程，
迟到结果会被忽略。没有可用备用端点、重试失败或总期限耗尽时，客户端仍可能收到 502 或 504。见[故障复盘](docs/incident-reviews.md#pr-08a)。

手工验证连接复用时，将示例复制为 `config/pulsegate.local.yaml`，仅保留 `127.0.0.1:9001` 端点。
用 `python3 tools/mock_upstream.py --port 9001 --name upstream-a --keep-alive` 启动上游，
通过 `--config config/pulsegate.local.yaml` 启动网关。连续访问 `/proxy/one` 和 `/proxy/two`，
核对上游两条业务请求的 `connection=N` 相同。健康检查单独建连。

顶层 `global_rate_limit` 在路由匹配前生效，`routes[].rate_limit` 在命中路由后、连接上游前生效。
两处都需要正的有限值 `requests_per_second` 和 `burst`。`per_client` 默认关闭，开启时按 TCP 对端 IP 分桶，
不信任客户端传入的 `X-Forwarded-For`。

超额请求返回 `429 Too Many Requests` 和向上取整的 `Retry-After` 秒数。`/metrics`
额外输出 `pulsegate_rate_limit_requests_total`，仅以 `scope`（global/route）和
`outcome`（allowed/rejected/key_capacity）聚合，绝不把 IP 用作标签。

示例中的 `/api/` 和 `/proxy/` 都直接转发获准的代理请求。网关不再保存响应供后续请求使用。
旧配置请删除整个 `routes[].cache` 块。网关过滤响应中的 `X-Cache`，保留 `Cache-Control` 等标准字段。
详见[配置与监控迁移](docs/config-migration.md#pr-06-移除响应缓存)。

代理还在上游连接池之前执行全局 in-flight 准入；达到默认 1024 个活动代理事务时，立即返回
`503 Service Unavailable` 与 `Retry-After: 1`，不会继续积压协程或创建连接。每个上游端点另有独立
熔断器：默认连续 3 个**上游**失败（连接、超时、协议错误，或启用了默认策略的 5xx）会进入 Open，
持续 5 秒；Open 期间不会访问该端点，冷却后只允许 1 个 Half-Open 探测。成功探测恢复 Closed，失败
探测重新开始冷却。客户端断开、服务器停机、路由限流与池准入失败不计为上游失败。连接池已限制每端点
连接数和 waiter 数；流式代理每次仅在下游上一块写完后读取下一块上游数据，因此慢下游不会形成无界待写
队列。端点连接数通过 `max_connections_per_endpoint` 调整。

## YAML 配置

`--config FILE` 启动服务，`--check-config FILE` 只加载和校验同一份配置，不绑定端口，也不探测上游。
检查成功不代表端口可用或上游可达。参见[本地示例](config/pulsegate.example.yaml)和[容器示例](config/pulsegate.docker.yaml)。

收到 `SIGHUP` 时，配置管理器在专用线程读取并校验候选配置，仅动态发布日志设置。
监听地址、线程数、Session 限制、全局限流、上游和路由变化都需要重启。校验失败时保留旧快照。

### 共享路由限流（PR 11–12）

默认构建无需 Redis。用 `-DPULSEGATE_ENABLE_REDIS=ON` 编译后，在[配置](config/pulsegate.redis.yaml)里指定 `redis.host` 并逐路由打开 `shared_rate_limit.enabled`。未编入支持时显式启用会被拒绝。关闭时不连 Redis。修改这些字段后需重启。

`redis.port` 默认 6379，`max_pending` 默认每个进程 64 个在途检查，满时立即走故障策略。键由 `key_prefix`（默认 `pulsegate:quota:`）与路由名拼接。共享同一桶的实例必须使用相同前缀、路径和额度参数。速率和容量上限均为 10⁹，空桶补满时间至多 365 天。

只适用于隔离网络中的单 Redis 服务，当前不支持 TLS、认证或集群重定向。每次检查使用独立 TCP 连接。见[双实例实验及回退](docs/benchmarks/p5-redis-quota.md)。

| 字段 | 默认值 | 含义 |
| --- | --- | --- |
| `enabled` | false | 是否启用异步配额检查 |
| `requests_per_second` | 1 | 每秒补充的令牌数，必须为有限正数 |
| `burst` | 1 | 令牌桶容量，至少为 1 |
| `timeout_ms` | 50 | 单次检查期限，允许 1 至 86400000 毫秒 |
| `failure_policy` | reject | 后端异常或超时时，reject 返回 503，local 沿用已通过的路由本地限流，要求已配置 `rate_limit` |

路由层支持注入异步检查。全局和路由本地限流通过后，按稳定路由名（配置路由使用 `config:<path_prefix>`）检查共享额度，再调用代理。明确拒绝时返回 429 和向上取整的 `Retry-After`，不会触发降级。共享检查失败不退回本地令牌，也不重放扣减。降级期间各实例独立保护，不能保证全局配额。

## 优雅停机

收到 `SIGINT` 或 `SIGTERM` 后，PulseGate 进入 draining：先停止监听新连接，`/readyz` 改为
`503 Service Unavailable`，既有 Keep-Alive 连接不会接收下一条请求；正在执行的 HTTP/代理事务则可在
grace period 内完成。通过 `server.graceful_shutdown_ms` 设置排空时间，默认 15 秒。

超过 grace period 仍未完成时，Server 会取消剩余 Session；这会级联取消其代理 Resolver、池 waiter 和
上游 socket。注册表清空后才释放 `AsioRuntime` 的 work guard，让 `io_context` 自然退出，而不是提前调用
`io_context.stop()`。

可以用下面方式做一次本机验收（端口可按需替换）：

```bash
./build/debug/app/pulsegate --config config/pulsegate.example.yaml &
server_pid=$!
curl --noproxy '*' http://127.0.0.1:8080/readyz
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

`/metrics` 通过 prometheus-cpp core 输出 Prometheus 文本，不新增监听端口。连接池实际排队、TCP 新建连接和一次完整代理调用分别计时。复用连接不会增加建连样本，故障切换也只记一次代理总耗时。升级前请核对[指标映射和 PromQL 示例](docs/metrics.md)，尤其是同名建连耗时指标的口径变化。

指标标签只使用方法、状态类别、路由名、配置的上游端点和有限枚举。请求 ID、客户端地址、限流键与完整 URL 不进入标签。

`pulsegate_proxy_body_frame_bytes` 统计当前等待写完的代理正文帧总字节数，
`pulsegate_proxy_body_frame_peak_bytes` 记录进程启动以来的峰值。两个值都包含分块编码开销，
不含响应头、结束帧、读缓冲或内核套接字缓冲。实测见 [P3 报告](docs/benchmarks/p3-proxy-baseline.md)。

第 6 章同步基线和静态文件组件默认关闭。用独立目录构建[示例](examples/CMakeLists.txt)，可避免选项写入日常 Debug 的 CMake 缓存。

```bash
cmake --preset debug -B build/examples -DPULSEGATE_BUILD_EXAMPLES=ON
cmake --build build/examples --parallel 4
ctest --test-dir build/examples -L examples --no-tests=error --output-on-failure
./build/examples/examples/pulsegate_sync_baseline --listen 127.0.0.1:8080
```

另开一个终端验证响应。如果本机设置了 HTTP 代理，`--noproxy '*'` 可以确保请求
直接访问回环地址：

```bash
curl --noproxy '*' --include http://127.0.0.1:8080/health
```

预期 Body 为 `hello world`。它有意一次只处理一条连接，方便与当前异步实现对照。

Release 构建：

```bash
cmake --preset release
cmake --build --preset release
```

Sanitizer 构建相互隔离：

```bash
cmake --preset asan
cmake --build --preset asan
ctest --preset asan

cmake --preset tsan
cmake --build --preset tsan
ctest --preset tsan
```

不要把 ASan/UBSan 与 TSan 放进同一个二进制；项目配置会主动拒绝这种组合。

## Fuzz 与静态分析

HTTP Parser 使用单独的 Clang/libFuzzer 构建，fuzzer 自带 ASan/UBSan。Ubuntu 上首次使用时需要安装
`clang-21` 和 `libclang-rt-21-dev`；后者提供 libFuzzer 运行时。

```bash
cmake --preset fuzz
cmake --build --preset fuzz
corpus_dir=$(mktemp -d)
cp -a tests/testdata/http/. "$corpus_dir"
./build/fuzz/tests/fuzz/pulsegate_http_parser_fuzz \
  "$corpus_dir" -dict=tests/fuzz/http_parser.dict \
  -artifact_prefix="$corpus_dir/" -runs=10000 -max_len=65536
rm -rf "$corpus_dir"
```

发现 crash 后，先让 libFuzzer 最小化输入，再将结果加入 `tests/testdata/http/` 和对应的确定性单元测试。
完整流程见 [tests/fuzz/README.md](tests/fuzz/README.md)。

clang-tidy 使用与普通 Debug 隔离的 Clang compilation database，先作为非阻断基线报告运行：

```bash
cmake --preset clang-tidy
cmake --build --preset clang-tidy
clang-tidy -p build/clang-tidy src/http/http_parser.cpp --quiet
```

排查异步 handler 调度时使用 `asio-tracking` 预设；它会产生大量诊断，只限 Debug：

```bash
cmake --preset asio-tracking
cmake --build --preset asio-tracking
./build/asio-tracking/app/pulsegate --config config/pulsegate.example.yaml
```

## 性能基准

第 22 章提供可复现的 Release `/healthz` worker 对照脚本。它会关闭 access log、预热后运行多轮
`wrk`，并保存原始输出及服务端 CPU/RSS 采样；结果目录默认不纳入版本控制。

```bash
cmake --preset release
cmake --build --preset release
tools/benchmark.sh --workers 1,2,4,8 --trials 3 \
  --connections 100 --load-threads 2 --warmup 5s --duration 15s
```

完整方法、实测数据与局限见
[v0.9.3 `/healthz` 多 Worker 基线](docs/benchmarks/v0.9.3-healthz-baseline.md)。不要将单机回环 RPS
外推为生产性能，也不要在没有 profile 证据时改动热路径。

## Docker 演示环境

第 23 章提供可复现的多阶段容器构建。最终 `runtime` 镜像只包含 PulseGate、CA 证书和一个
UID/GID 为 `10001` 的无 shell 运行用户；编译器、CMake、Git、Boost 头文件与源码都留在 build
stage。`compose.yaml` 使用同一份 Dockerfile 构建两个确定性的 Python mock upstream，并让网关通过
Docker DNS 轮询它们。演示环境仅使用 Compose 服务名，接入外部域名前请按[容器配置说明](docs/docker-quickstart.md)移除 gateway 的 `dns` 覆盖。

需要 Docker Engine 与 Compose v2。首次运行会下载 Ubuntu 24.04 基础镜像并在 build stage 获取固定的
yaml-cpp 源码：

```bash
docker compose config
docker compose up --build -d
docker compose ps
curl --noproxy '*' --include http://127.0.0.1:8080/livez
curl --noproxy '*' --include http://127.0.0.1:8080/api/demo
docker compose logs gateway
```

重复请求 `/api/demo`，响应会在 `upstream-a` 与 `upstream-b` 间轮转。Compose 以只读根文件系统运行
所有服务，把网关 YAML 通过 `:ro` 挂载，并给 gateway 配置 `init: true`、`STOPSIGNAL SIGTERM` 和
20 秒 stop grace period；`docker compose stop gateway` 可用于验证优雅停机。验收结束后清理：

```bash
docker compose down --volumes
```

若 Docker build 所在网络必须经 HTTP(S) 代理访问 Ubuntu 软件源或 GitHub，`Dockerfile` 只在 build
stage 接收标准代理参数；不要把具体代理地址写入仓库：

```bash
docker compose build \
  --build-arg HTTP_PROXY \
  --build-arg HTTPS_PROXY \
  --build-arg NO_PROXY
```

这些值仅用于构建时下载依赖，最终 runtime 镜像不包含它们。

运行时镜像也可以单独检查：

```bash
docker build --target runtime -t pulsegate:1.0.0 .
docker run --rm --read-only --tmpfs /tmp --user 10001:10001 pulsegate:1.0.0 --version
```

基础镜像使用 Ubuntu 的固定发行版标签 `24.04`，生产发布应进一步锁定到 digest，并配合镜像扫描或 SBOM
工具持续更新。不要使用未带版本的 `latest` 作为发布镜像唯一标签。

## 开发检查

格式化本阶段源码：

```bash
clang-format -i \
  app/*.cpp include/pulsegate/core/*.h include/pulsegate/http/*.h \
  include/pulsegate/net/*.h include/pulsegate/runtime/*.h \
  src/core/*.cpp src/http/*.cpp src/net/*.cpp tests/unit/*.cpp \
  tests/integration/*.cpp
```

通过构建生成的编译数据库运行静态检查：

```bash
clang-tidy -p build/clang-tidy \
  app/pulsegate_main.cpp app/pulsegate_sync_main.cpp \
  src/core/version.cpp src/http/*.cpp src/net/*.cpp \
  tests/unit/smoke_test.cpp tests/integration/*.cpp
```

临时将警告视为错误：

```bash
cmake -S . -B build/werror \
  -DPULSEGATE_BUILD_TESTS=ON \
  -DPULSEGATE_WARNINGS_AS_ERRORS=ON
cmake --build build/werror
```

## Git 工作流

开发约定集中在 [CONTRIBUTING.md](CONTRIBUTING.md)。建议一个 Issue 对应一个
短生命周期分支，通过 Pull Request 合入 `main`。提交信息使用：

```text
<type>(<scope>): <imperative summary>
```

例如：

```text
build(cmake): bootstrap C++20 Boost.Asio project
test: add initial GoogleTest target
```

## 当前目录

```text
.
├── .github/                 # Issue 与 PR 模板
├── app/                     # 可执行程序装配
├── cmake/                   # 项目选项、Sanitizer、依赖
├── docs/                    # 开发文档
├── include/pulsegate/       # 公共头文件
├── src/                     # 库实现
├── tests/                   # 单元测试与真实回环网络集成测试
├── CMakeLists.txt
├── CMakePresets.json
└── PROJECT_TUTORIAL.md
```

只创建当前阶段需要的目录；后续模块在对应章节加入，避免堆积空文件。
