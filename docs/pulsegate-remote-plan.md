# 远程开发与部署计划

本文件维护**远端目录布局、交接归档规范**（[布局](#remote-layout)、[证据](#remote-evidence)）及 D1–D4 历史演练记录；不是当前发布验收计划或逐命令部署手册。当前执行见[验收计划](acceptance-plan.md)和[开发交接](development-status.md)，远端操作以[单机发布与回退](../deploy/compose/README.md)、[监控指南](../deploy/monitoring/README.md)为准。

[首轮 ECS 回归](benchmarks/ecs-first-regression.md)已完成 P0 与 P1 的同机对照。P0–P5 已合入主线；D3 单机部署工具经 [#43](https://github.com/Yjjvae/pulsegate/pull/43)、D4 可选监控经 [#52](https://github.com/Yjjvae/pulsegate/pull/52) 合入。以下早期结果只适用于当时的镜像、配置和工具。

默认演示采用一台 Linux 主机、一个网关和两个模拟上游，允许短暂停机。[Redis 双网关实验](benchmarks/p5-redis-quota.md)使用独立编排，复测时需单独准备环境。

## 一、当前状态与分工

D4 以后的验收与性能实验以[双线规划](acceptance-plan.md)为唯一执行计划；本轮 A0 本地候选及 ECS 上机前的预算、资源、验收门槛和回退制品要求见[A0 基线](benchmarks/a0-acceptance-baseline.md)，最新进度见[开发交接](development-status.md)。本文件不单独维护同一组阶段待办或预算。

- 历史 P0 和 P1 首次实验分别检出 `b852b41` 和 `a6a13b4`，工具与被测源码需分别记录完整 SHA；当前复测使用各被测版本配套配置。
- 历史重构侧负责 C++、CMake、Dockerfile、默认 Compose、示例 YAML、现有 CI 和压测工具，交付配置迁移说明、验证命令和可回退版本。当前 A/T 分工以[双线规划](acceptance-plan.md)为准。
- 历史部署侧负责远端目录、端口、版本清单、运行记录和回滚演练；涉及核心和部署的文件分 PR 维护，前置核心提交合入后再用固定提交验证部署，不同时维护两份启动逻辑。
- 部署失败按失败范围处理。远端工具缺失、端口占用和机器负载问题在部署侧修复。相同版本在干净环境可复现的代理错误提交给重构侧，附请求、日志和复现步骤。

## 二、并行安排与验收

下表是 P0–P5 阶段的原始远端验证安排与条件（历史留档），不代表这些任务仍未完成或每项均已在 ECS 验收；实际演练记录和报告见下文、[开发交接](development-status.md)及[文档索引](README.md)。当前 A1–A4/T0–T5 另见验收计划。

| 重构阶段 | 远端工作 | 进入下一步的证据 |
|---|---|---|
| P0 基线 | SSH、独立检出、Debug 构建、CTest。工具可取后建立远端 Release 基线 | 新目录可重复构建，记录测试数量、失败项、每轮原始数据和版本 |
| P1 连接池 | 同机比较修复前后，覆盖关闭连接、排队唤醒、完整 503、发头后截断 | close 连续 4 次完整 200 且 4 条业务连接，复用对照只建 1 条。首个响应截断、第二个响应正常时，排队请求能成功，状态和传输结果可区分 |
| P2 入口精简 | 用新版本示例重新生成部署配置，跑双上游演示并演练回退 | 新配置通过检查，含已删除字段的旧配置明确失败，代理正文正确，旧版本可恢复 |
| P3 流式响应 | 用 P1 正确结果作主对照，补测 P2，隔离功能删除的影响。复测慢读、取消、停机 | 正文逐字节一致，记录在途正文峰值、RSS、首字节和 P99，超时和退出后租约回收 |
| P4 日志与指标 | 逐次验证运行库、日志和指标映射，再固定 Grafana 查询及发布流程 | 新镜像可独立运行，客户端状态与日志一致，负载停止后排队指标回落，回退演练通过 |
| P5 以后 | 原计划按需复测双实例 Redis 共享配额，后续动态配置和 Kubernetes 另评估；[延期方案](acceptance-plan.md#deferred-plans) | 默认单实例仍可独立启动，额外组件按需启用 |

**历史阶段留下的复测注意点**（现行迁移和测试规则以链接的指南为准）

1. PR 04 已从[容器配置](../config/pulsegate.docker.yaml)移除 `server.output_high_water_bytes`、`server.output_low_water_bytes` 和 `upstreams[].pool_shards`。沿用 P0 配置将导致启动失败，见[迁移说明](config-migration.md)。从被测版本生成配置，同时检查缓存、静态路由和 CLI 依赖。
2. P1 修正了传输错误归因，P4 迁移了日志和指标。保存客户端结果、网关原始日志和 `/metrics` 快照，按[指标口径](metrics.md)核对新旧标签、单位和桶边界。禁止直接拼接语义变化前后的成功率曲线。
3. P0 复现脚本和代理压测脚本默认调用 `build/p0-release/app/pulsegate`。比较不同阶段时显式设置 `PULSEGATE_BIN` 并记录二进制哈希。现有 truncated 场景对所有请求都截断，验证 B 成功要用 P1 新增的按请求切换响应的测试。

## 三、第一轮远程开发

<a id="remote-layout"></a>

### 现行远端独立目录布局

下面是当前统一维护的远端目录与隔离约定，路径为建议位置，不声明实际 ECS 或 SSH 账号已经配置；其他开发/部署指南链接此处。独立源码、构建和结果目录，不复制 WSL 的 build；排除凭证。

| 用途 | 建议位置 | 约定 |
|---|---|---|
| 日常开发 | `~/src/pulsegate` | Remote-SSH 编辑，调试实例绑定回环 18080 |
| 对照实验 | `~/lab/pulsegate/<sha>` | 固定提交独立检出，构建目录独立，压测脚本用回环临时端口 |
| 演示服务 | `/opt/pulsegate/releases/<release-id>/` | 独立 Compose 项目名，宿主机回环 8080，配置只读 |
| 实验归档 | `~/results/pulsegate/<sha>/<run-id>/` | 保存环境、命令、配置摘要、各轮数据及异常样本，排除凭证 |

### 第一轮远端准备（历史记录）

- 当时列出的通用准备项：配置 SSH 密钥和普通开发账户，准备 Git、C++20 编译器、CMake、Ninja、Boost 1.83+、GDB、Python 3；压测另装 Go，容器演示再装 Docker Compose。原项未打勾，D2 已记录完成 SSH 隧道和重启验证，但该记录不能确认当前 SSH 账号及权限仍有效。再次上机前核对现状，不把旧清单当作重新配置的任务。依赖以对应提交的[依赖说明](dependencies.md)为准。
- 历史完成：从远端可取得的提交独立检出。未同步 WSL 的 build 目录，旧 CMake 缓存可能仍引用更名前的路径；开发与实验不共用检出目录。
- 历史完成：在远端源码根目录完成首次验证，确认 CTest 实际发现测试。异步生命周期改动另跑独立 ASan 和 TSan 构建。以下为当时验证命令（当前构建见[开发指南](development.md)）：

```bash
git rev-parse HEAD
git status --short
cmake --preset debug
cmake --build --preset debug --parallel 2
ctest --preset debug --output-on-failure --no-tests=error
```

- 历史完成：首轮 P0 在独立检出中完成。以下命令仅用于当时的 P0 检出。当前主线请按[压测说明](../benchmarks/README.md)另建结果目录。

```bash
cmake -S . -B build/p0-release -G Ninja -DCMAKE_BUILD_TYPE=Release -DPULSEGATE_BUILD_TESTS=OFF
cmake --build build/p0-release --target pulsegate --parallel 2
export PULSEGATE_BIN="$PWD/build/p0-release/app/pulsegate"
python3 tools/reproduce_proxy.py
tools/benchmark_proxy.sh
```

- 历史实验口径：首轮采用 4 worker、100 并发、预热 5 秒、测量 15 秒、3 轮。比较直连、短连接、复用和慢上游，另测 4 KiB、256 KiB、1 MiB 普通与慢读响应。记录成功 RPS、P50/P99、错误分类、正文异常、业务建连、CPU 和峰值 RSS。
- 当时的对照约束：同机压测期间暂停编译，记录其他负载和 CPU 配额，先查直连余量；若机器无法支撑该配置，降低并发后重跑全部对照。WSL2 和云主机分别成表。P0 短连接三轮零成功仅用于故障分析，不能作为计算提速倍数的分母。现行性能复测条件以[验收计划](acceptance-plan.md)为准。

## 四、演示部署与回退

早期手动部署和回退规划已由 D3 的实际本地镜像发布工具替代（见下方历史记录）。当前逐命令操作及自动回退边界以[单机 Compose 发布](../deploy/compose/README.md)为准，监控操作以[监控指南](../deploy/monitoring/README.md)为准；真实业务、固定采样、恢复目标与发布门禁以[验收计划](acceptance-plan.md)为准。这里只保留远端安全与交接约束，不再另维护一套手工发布步骤。

- 默认 [Compose](../compose.yaml) 使用固定项目名，宿主端口映射为 `8080:8080`，远端演示用独立项目和只绑定回环的 `127.0.0.1:8080:8080`，检查实际展开配置不包含额外全接口映射；从开发机仅通过[发布手册中的回环 SSH 转发](../deploy/compose/README.md#切换与回退)访问，不直接暴露公网。实际目录/端口见[远端布局](#remote-layout)。
- 候选及上一健康版本均保留配套源码、镜像、配置、工具及校验值。应用排空期默认 15 秒、默认 Compose stop 宽限期 20 秒（按被测提交和实际配置复核）；容器终止宽限期必须大于应用排空期。具体验证及启动前检查参见发布手册。
- 模拟业务的网关 `/livez`、`/readyz` 及经网关转发到模拟上游的 `/api/hello` 启动复验、单上游故障和 SIGTERM 仿真不能代替实际业务验证；当前故障/回退采样按 A3。首次部署无前版可恢复须停止异常实例并保留诊断，单机切换可能短暂停机。
- D3 已提供单机模拟业务上线自动冒烟：[服务单元](../deploy/compose/pulsegate-demo.service) 的 `ExecStartPost` 调用 [health](../deploy/compose/health) 核对网关状态及代理精确正文；[activate](../deploy/compose/activate) 在启动或复验失败后尝试恢复上一版，仍须核对实际恢复结果。尚未实现的是端到端版本标签构建/按摘要发布流水线和真实业务验收；真实应用适配、共享配额制品回退及公网域名、HTTPS、真实上游和访问范围须另按当前计划评审。

## 五、每次交接记录

<a id="remote-evidence"></a>

### 现行远端交接与实验归档规范

以下字段为统一的远端证据索引；不以模板的存在冒充实测，未验证项单列，归档排除凭证及真实生产配置。

| 项目 | 应记录内容 |
|---|---|
| 版本 | 阶段、源码 SHA、工具 SHA、镜像摘要、配置校验值 |
| 环境 | 主机、CPU 配额、内存、内核、编译器、依赖、并行任务 |
| 验证 | 测试通过数与总数、复现命令、异常样本、原始结果路径 |
| 发布 | 候选版本、上一可用版本、实际切换和恢复时间 |
| 结论 | 通过、需修复或环境不足，记录下一步及负责侧 |

历史首个里程碑到远端 Debug 测试通过、P0 基线归档为止。该里程碑已完成，D2 已验证独立 Compose、配置回退、SSH 隧道和重启。以下 D3/D4 为历史演练事实及适用范围，不是本轮 ECS 结果。

## D3

2026-12-16，首轮在 ECS 上验证同机 Registry 和版本化回退，后续已精简为[本地镜像发布](../deploy/compose/README.md)。应用基于已合并 PR #42 的 `105724220cdd9bf7bcf9ecb028fba99e6583a43b`。P4 尚未进入这个镜像。独立检出后使用 Dockerfile 的 runtime 和 mock-upstream 阶段，离线提供固定提交的 yaml-cpp 源码，镜像包和发布工具经 SHA-256 校验后导入。两个仓库的 manifest 摘要分别为

- gateway `sha256:b9ce1dc7e0063c4b75a970cc75eb23dffb5a46bb84ac1687b39f8fe96cb9cf40`
- mock `sha256:bf6754426dfcf96947cbcd4517c37f0571cc3059ca4a4b9e265f9539989f414d`

| 演练 | 实测结果 |
|---|---|
| 无效 YAML | 预检报错，旧网关容器 ID 保持不变 |
| 有效 YAML，代理路由错误 | 候选 /api/hello 返回 404，自动恢复 28fe95e 的两个镜像及配置，业务检查通过。02:50:12 至 02:50:50 UTC |
| 正常发布 | 02:51:04 至 02:51:24 UTC，启用 1057242 并核对实际镜像。两段时间都是整个操作用时，未测连续断流时长 |
| 实例正常重启 | 启动期间有连接被拒绝，完成就绪后 /livez、/readyz、/api/hello 均为 200，正文正确，两个上游成功计数均非零。仓库和网关只监听回环 |

部署测试 3/3。原始记录保存在部署工作目录的 fault.log、release.log、refs、reboot.log 和云端受限 attempt 目录，不提交真实配置。复测当前主线时按[指标口径](metrics.md)核对 P4 的日志和指标，再确定仪表盘查询。

### 单机精简和上游故障复测

D3 精简后直接使用本地镜像标签和镜像 ID，保留当前和上一版本，取消同机仓库和发布脚本。切换前校验 YAML，启动时保留文件、镜像与端口检查，启动后由 systemd 统一验收代理响应。

2026-12-16，临时检出本地 PR 08B 的 `b04b6be`（含 08A），通过 ECS Compose 双上游环境复测。此提交未随部署 PR 一起发布。每轮后台执行 docker compose stop upstream-a，发起两次 GET，等待停止完成再发十次。请求间隔约 0.3 秒，逐次检查状态和完整正文。恢复后另发 30 次请求检查服务与两台上游的成功计数。

| 客户端超时 | 完整 200 | 耗时中位数 | 最慢 |
|---|---:|---:|---:|
| 3 秒 | 12/12 | 1.17 ms | 2.002 s |
| 15 秒 | 12/12 | 1.12 ms | 2.001 s |

两轮均未重现客户端 502、504 或超时。每轮 A 的 timeout 和 truncated 计数各增加 1，B 的成功计数增加 11。上游失败仍有约 2 秒的尾延迟。本次只覆盖顺序 GET，无法据此推断并发下的失败率或其他方法的重试行为。

## D4

本轮演练所用网关源码为当时主线 `7208b23`，独立 Compose 项目，默认网关未启用 Redis。ECS 将代理路径改错后，配置预检通过，业务检查失败，实际自动恢复 `1057242-local` 并重新检查正文；随后才正常激活 `7208b23`，健康检查和 /api/hello 通过。演练源码与后续合入的部署及监控工具是不同版本边界。原始归档位置、校验清单及实际工具文件与候选的字节比对见 [A0 基线](benchmarks/a0-acceptance-baseline.md)。不能把 `7208b23` 当成当时错误发布的实际回退目标，也不能据这一模拟业务结果声明 Redmine 读写或 Redis 共享配额业务回退通过。

[可选监控](../deploy/monitoring/README.md)采用 Prometheus 和只读 Grafana。历史实验配置通过 promtool 检查。WSL 与 ECS 均通过 Grafana 数据源访问六个面板查询，抓取状态和就绪状态各为 1，队列回落至 0。冒烟流量下的直方图估计值不作为性能基线。SSH 隧道验证了只读仪表盘和健康接口。监控工具后来经 #52 合入；原始归档的监控 Compose 和主线相比少了两个服务的 `restart: unless-stopped`，需按当前版复核重启与监控规则。跨版本不混合不同语义的同名指标。

### P5 独立复测

同一提交另构建 Redis 开关开启的镜像，使用 compose.redis.yaml 的双网关拓扑和独立 Redis，替换为已传输的本地镜像后运行 tools/check_redis_quota.py。监控面板只采集默认单网关。两处环境均通过脚本断言，ECS 结果如下。

| 场景 | 结果 |
|---|---|
| 普通路由 | 40/40 返回 200，校验正文 |
| 共享严格配额 | 约 1.95 秒交替请求 40 次，7 次 200、33 次 429，Redis EVAL 40 次 |
| Redis 暂停、离线 | 两台网关的严格路由均返回 503，本地降级、普通路由与存活探针均返回 200 |
| 恢复 | 两台均恢复放行，每台 fallback 累计 2，pending 回到 0 |

共享配额实验容器已清理，单网关和可选监控按当时记录保留。原始记录为独立实验目录中的 ecs.log、quota.log 和 monitor.log，不随仓库提交。以上仅证明当时独立共享限流实验，不是共享配额业务的跨版本发布回退。若上线依赖 Redis 的路由，应按 [A3 验收计划](acceptance-plan.md) 保留并核验启用 Redis 的兼容健康制品及匹配桶状态和配置；P4 不可用作此类路由的回退版本，关闭共享配额只是降级，不等同兼容版本回退。
