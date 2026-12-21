# 远程开发与部署计划

[首轮 ECS 回归](benchmarks/ecs-first-regression.md)已完成 P0 与 P1 的同机对照。主线已合入 P5，当前版本见[开发交接](development-status.md)。[D3 单机部署与回退](https://github.com/Yjjvae/pulsegate/pull/43)单独跟踪，早期演练结果只适用于当时的镜像和配置。

默认演示采用一台 Linux 主机、一个网关和两个模拟上游，允许短暂停机。[Redis 双网关实验](benchmarks/p5-redis-quota.md)使用独立编排，复测时需单独准备环境。

## 一、当前状态与分工

D4 以后的验收与性能实验按[双线规划](acceptance-plan.md)推进。A 线承接部署验证和 ECS 调度，T 线负责核心性能实验。A 线先验证 v2.0 候选，单独复测 T 线提供的优化提交，两组结果分开记录。

- P0 和 P1 首次实验分别检出 `b852b41` 和 `a6a13b4`，记录工具及被测源码的完整 SHA。后续阶段使用配套配置。
- **重构侧**维护 C++、CMake、Dockerfile、默认 Compose、示例 YAML、现有 CI 和压测脚本。每次变更同时提供配置迁移说明、验证命令和可回退版本。
- **部署侧**维护远端目录、端口、版本清单、运行记录和回滚演练。部署模板通过独立 PR 维护。涉及双方的文件由重构侧先合并，部署侧基于该提交验证，避免同时维护两份启动逻辑。
- 部署失败按失败范围处理。远端工具缺失、端口占用和机器负载问题在部署侧修复。相同版本在干净环境可复现的代理错误提交给重构侧，附请求、日志和复现步骤。

## 二、并行安排与验收

| 重构阶段 | 远端工作 | 进入下一步的证据 |
|---|---|---|
| P0 基线 | SSH、独立检出、Debug 构建、CTest。工具可取后建立远端 Release 基线 | 新目录可重复构建，记录测试数量、失败项、每轮原始数据和版本 |
| P1 连接池 | 同机比较修复前后，覆盖关闭连接、排队唤醒、完整 503、发头后截断 | close 连续 4 次完整 200 且 4 条业务连接，复用对照只建 1 条。首个响应截断、第二个响应正常时，排队请求能成功，状态和传输结果可区分 |
| P2 入口精简 | 用新版本示例重新生成部署配置，跑双上游演示并演练回退 | 新配置通过检查，含已删除字段的旧配置明确失败，代理正文正确，旧版本可恢复 |
| P3 流式响应 | 用 P1 正确结果作主对照，补测 P2，隔离功能删除的影响。复测慢读、取消、停机 | 正文逐字节一致，记录在途正文峰值、RSS、首字节和 P99，超时和退出后租约回收 |
| P4 日志与指标 | 逐次验证运行库、日志和指标映射，再固定 Grafana 查询及发布流程 | 新镜像可独立运行，客户端状态与日志一致，负载停止后排队指标回落，回退演练通过 |
| P5 以后 | 按需复测双实例 Redis 共享配额。动态配置和 Kubernetes 分别按 P6、P7 评估 | 默认单实例仍可独立启动，额外组件按需启用 |

**三个容易遗漏的冲突**

1. PR 04 已从[容器配置](../config/pulsegate.docker.yaml)移除 `server.output_high_water_bytes`、`server.output_low_water_bytes` 和 `upstreams[].pool_shards`。沿用 P0 配置将导致启动失败，见[迁移说明](config-migration.md)。从被测版本生成配置，同时检查缓存、静态路由和 CLI 依赖。
2. P1 修正了传输错误归因，P4 迁移了日志和指标。保存客户端结果、网关原始日志和 `/metrics` 快照，按[指标口径](metrics.md)核对新旧标签、单位和桶边界。禁止直接拼接语义变化前后的成功率曲线。
3. P0 复现脚本和代理压测脚本默认调用 `build/p0-release/app/pulsegate`。比较不同阶段时显式设置 `PULSEGATE_BIN` 并记录二进制哈希。现有 truncated 场景对所有请求都截断，验证 B 成功要用 P1 新增的按请求切换响应的测试。

## 三、第一轮远程开发

| 用途 | 建议位置 | 约定 |
|---|---|---|
| 日常开发 | `~/src/pulsegate` | Remote-SSH 编辑，调试实例绑定回环 18080 |
| 对照实验 | `~/lab/pulsegate/<sha>` | 固定提交独立检出，构建目录独立，压测脚本用回环临时端口 |
| 演示服务 | `/opt/pulsegate/releases/<release-id>/` | 独立 Compose 项目名，宿主机回环 8080，配置只读 |
| 实验归档 | `~/results/pulsegate/<sha>/<run-id>/` | 保存环境、命令、配置摘要、各轮数据及异常样本，排除凭证 |

- [ ] 配置 SSH 密钥和普通开发账户。准备 Git、C++20 编译器、CMake、Ninja、Boost 1.83+、GDB、Python 3。压测另装 Go，容器演示再装 Docker Compose。依赖以对应提交的 [依赖说明](dependencies.md) 为准。
- [x] 从远端可取得的提交独立检出。不要同步 WSL 的 build 目录，旧 CMake 缓存仍可能引用更名前的路径。开发与实验不共用检出目录。
- [x] 在远端源码根目录完成首次验证，确保 CTest 实际发现测试。异步生命周期改动另跑独立 ASan 和 TSan 构建。

```bash
git rev-parse HEAD
git status --short
cmake --preset debug
cmake --build --preset debug --parallel 2
ctest --preset debug --output-on-failure --no-tests=error
```

- [x] 首轮 P0 在独立检出中完成。以下命令仅用于当时的 P0 检出。当前主线请按[压测说明](../benchmarks/README.md)另建结果目录。

```bash
cmake -S . -B build/p0-release -G Ninja -DCMAKE_BUILD_TYPE=Release -DPULSEGATE_BUILD_TESTS=OFF
cmake --build build/p0-release --target pulsegate --parallel 2
export PULSEGATE_BIN="$PWD/build/p0-release/app/pulsegate"
python3 tools/reproduce_proxy.py
tools/benchmark_proxy.sh
```

- [x] 首轮沿用 4 worker、100 并发、预热 5 秒、测量 15 秒、3 轮。比较直连、短连接、复用和慢上游，另测 4 KiB、256 KiB、1 MiB 普通与慢读响应。记录成功 RPS、P50/P99、错误分类、正文异常、业务建连、CPU 和峰值 RSS。
- [x] 同机压测期间暂停编译，记录其他负载和 CPU 配额。先查直连余量。若机器无法支撑该配置，降低并发后重跑全部对照。WSL2 和云主机分别成表。P0 短连接三轮零成功仅用于故障分析，不能作为计算提速倍数的分母。

## 四、演示部署与回退

1. **准备候选版本。** 复用 [现有 CI](../.github/workflows/ci.yml) 的测试和 Compose 冒烟。保存源码 SHA、网关与上游镜像摘要、Compose 文件、配套 YAML 及校验值。首次手动发布，保留上一套完整文件和可用镜像。
2. **检查端口。** [默认 Compose](../compose.yaml) 使用固定项目名和 `8080:8080`。远端演示使用独立项目名，在部署副本中将端口替换为 `127.0.0.1:8080:8080`。检查最终 `docker compose config` 展开结果，确保没有附加的全接口映射。开发者可用 `ssh -N -L 28080:127.0.0.1:8080 pulsegate` 访问演示，假设本地已配置该 SSH 别名。
3. **启动前检查。** 当前版本先运行 `docker compose config -q` 检查编排文件，再用隔离的候选实例实际加载 YAML，核对挂载路径和读取权限。PR 04 起可在启动前执行 `docker compose run --rm --no-deps gateway --check-config /etc/pulsegate/config.yaml`。当前应用排空期 15 秒，Compose 宽限期 20 秒。后续保持容器宽限期大于应用排空期。
4. **验收。** 上游健康后检查 `/livez`、`/readyz`，多次访问 `/api/hello` 核对状态、正文和上游标识。停一台模拟上游，记录摘除与恢复过程。恢复后验证两台均可服务。另在持续请求中发送 SIGTERM，记录在途请求、断流和退出时间。
5. **回退。** 配置预检失败时保留原服务。切换后若就绪超时、正文错误或关键请求持续失败，保存候选日志，用同一演示项目名恢复上一版镜像、Compose 和 YAML，再跑相同验收。首次发布无上一版时停止异常实例，保留诊断材料。单实例替换可能短时中断。
6. **后续自动化。** 手动发布和回退各成功一次后，再考虑由版本标签生成镜像、按摘要部署并自动冒烟。公网域名、HTTPS、真实上游和访问范围另行评审。

## 五、每次交接记录

| 项目 | 待填写 |
|---|---|
| 版本 | 阶段、源码 SHA、工具 SHA、镜像摘要、配置校验值 |
| 环境 | 主机、CPU 配额、内存、内核、编译器、依赖、并行任务 |
| 验证 | 测试通过数与总数、复现命令、异常样本、原始结果路径 |
| 发布 | 候选版本、上一可用版本、实际切换和恢复时间 |
| 结论 | 通过、需修复或环境不足，记录下一步及负责侧 |

首个里程碑到远端 Debug 测试通过、P0 基线归档为止。该里程碑已完成，D2 已验证独立 Compose、配置回退、SSH 隧道和重启。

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

主线 `7208b23`，独立 Compose 项目。默认网关未启用 Redis。ECS 将代理路径改错后，配置预检通过，业务检查失败，自动恢复 `1057242-local` 并重新检查正文。随后切换正常版本，健康检查和 /api/hello 通过。

[可选监控](../deploy/monitoring/README.md)采用 Prometheus 和只读 Grafana。配置通过 promtool 检查。WSL 与 ECS 均通过 Grafana 数据源访问六个面板查询，抓取状态和就绪状态各为 1，队列回落至 0。冒烟流量下的直方图估计值不作为性能基线。SSH 隧道验证了只读仪表盘和健康接口。

### P5 独立复测

同一提交另构建 Redis 开关开启的镜像，使用 compose.redis.yaml 的双网关拓扑和独立 Redis，替换为已传输的本地镜像后运行 tools/check_redis_quota.py。监控面板只采集默认单网关。两处环境均通过脚本断言，ECS 结果如下。

| 场景 | 结果 |
|---|---|
| 普通路由 | 40/40 返回 200，校验正文 |
| 共享严格配额 | 约 1.95 秒交替请求 40 次，7 次 200、33 次 429，Redis EVAL 40 次 |
| Redis 暂停、离线 | 两台网关的严格路由均返回 503，本地降级、普通路由与存活探针均返回 200 |
| 恢复 | 两台均恢复放行，每台 fallback 累计 2，pending 回到 0 |

共享配额实验容器已清理，单网关和可选监控保留。原始记录为独立实验目录中的 ecs.log、quota.log 和 monitor.log，不随仓库提交。
