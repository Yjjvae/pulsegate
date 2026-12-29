# PulseGate 开发交接

本页是当前开发交接与历史阶段验证证据索引。先看最新「状态更新」获取当前进度；后续「下一步」及「主线状态」为历史交接快照。当前执行与发布验收标准只维护在[现行 A/T 验收计划](acceptance-plan.md)，当前操作以[开发指南](development.md)为准。[故障复盘](incident-reviews.md)记录各阶段的故障现象和验证结果；后续代表性修复按阶段追加现象、最小复现、根因、取舍和验证证据，保留原始数据与当时结论的适用范围。

## 2026-12-29 状态更新

[下游 HTTPS 首版验收与性能基线](benchmarks/https-termination-baseline.md)限定通过（SCOPED_PASS，独立实证复核）。[候选 #83](https://github.com/Yjjvae/pulsegate/pull/83) 最终提交 `fdef528` 与实际编译的 `2a3c0ef` 仅差一项测试修改，66 项 Release 编译输入一致。最终适用 CI 6/6；同一四核制品的 2 项功能冒烟、16 个正式窗口均正确，代理 1,409,205 次、直连 1,509,097 次。4 KiB/100 长连接 HTTP→HTTPS 19,216.78→15,373.80 RPS，1 MiB/100 长连接 926.13→651.18，4 KiB/16 新连接 8,905.70→1,881.93；短连 56,475 次完整 TLS 握手均未恢复。这里是下游 TLS 开销与协议正确性的受限证据，不是旧 main 明文回归、生产容量或正式发布结论。HTTPS 实现范围与复测策略见对应报告；合并和发布另行确认。

## 2026-12-28 状态更新

[T3.2 固定长度响应](benchmarks/t32-content-length.md)经 [PR #81](https://github.com/Yjjvae/pulsegate/pull/81) 合入 `7092d579`。在 4 vCPU、100 活跃客户端的同机对照中，4 KiB 正确吞吐 +8.34%，达到独立小响应目标；1 MiB 网关 CPU 秒/GiB −3.975%，未达到预设的 −5%。三档普通负载吞吐均在 4/4 对中提高，34 个正式窗口共 4,862,400 次完整正确响应。限定采用，不包含 T3.1 候选，也不是生产容量结论。

[T3.1 分段写入响应块](benchmarks/t31-scatter-gather.md)完成同机 A/B：[候选 #79](https://github.com/Yjjvae/pulsegate/pull/79) 的 1 MiB 网关 CPU 秒/GiB +0.21%，仅 2/4 对改善，未达到至少降低 5% 且 3/4 对改善的采用条件。34 个正式窗口完整正确；保留负结果，不建议合入此候选。

[P7.3 双节点 Redis 共享限流](benchmarks/p73-kubernetes-redis-quota.md)已限定通过：扩容、替换、兼容配置滚更及回退均未重置额度；隔离 Redis Service 时严格路由返回 503，恢复后继续使用未满一枚令牌的原桶。前段 19 次与同桶续测 13 次合计 32/32 符合预期，严格放行共 4 次。本轮不验证 Redis 高可用、持久化或吞吐。

P7.1 启动时记录：新增[双副本静态 Kubernetes 部署示例](../deploy/kubernetes/README.md)，使用现有信号与停机机制。当前清单候选不代表实际集群验收；待记录正常删除、在途排空、滚动更新与错误配置回退的实证。P7.3 与 P6 未在本次实施。

[P7.2 双节点容量与长空闲连接复用回归](benchmarks/p72-kubernetes-capacity.md)已独立限定通过（SCOPED_PASS）：保留原 AB 预热 LIMITED、B 长间隔 stale TCP 假设与失效连接修复实证。修复候选 `4df366e` 经 [PR #76](https://github.com/Yjjvae/pulsegate/pull/76) 合入主线 `97d8e88`（合并提交 tree 与候选完全一致）；适用 CI 6/6，Debug/ASan 10/10（各自）、独立 TSan 24/24。实际 13/13 窗口 3,537,561 次完整正确，其中代理 2,431,293 次；B 长空闲回归 254,431 次全正确，A/B 单节点控制 24,612.68/25,416.32 RPS，AB100/AB200 47,021.88/46,644.31 正确 RPS，AB200 相对两单节点控制吞吐和为 93.23%。这是总活跃客户端 closed-loop 的限定实测，不等同生产 SLA、最大容量或合并后再次压测。

[T3.0 容量摸底及修复分段复测](benchmarks/t3-capacity-profile.md)已完成本轮探索；保留原 1000 活跃 LIMITED 证据与 Strand-only 两版未通过的对照。同一组合制品调 idle 8→1000 的干预显著减少上游新建连并消除该窗口错误，hot-only 也完成 1000 活跃探索；未证明 strand 的独立性能收益或必要性。维护者选择保留 strand 架构。组合候选 `60b5a416` 的完整正常复测在 100/300/1000 活跃正式段均零错误（18,261.35/17,013.36/14,518.87 RPS），低活跃 10,000 同 socket 驻留再次通过。第一窗口默认 2000 过载有两次未分类传输错误、RC1/LIMITED；独立补测 RC0，其 512/512 活跃预热仍因容量保护未通过。1000/512 作为本工作负载均衡候选；实际原件按两窗口 34+40 项核验。该候选已由 [PR #73](https://github.com/Yjjvae/pulsegate/pull/73) 合入主线 `82f7fd0`；正常 PR CI 6/6 与独立受影响 TSan 102/102 通过。这里仍记录候选实机窗口，不等同合并后重新压测或正式发布验收。轻量固定 profile 切换仅作后续提案，详细追溯见[复盘](incident-reviews.md)。

## 2026-12-27 状态更新

[v2.0.0](https://github.com/Yjjvae/pulsegate/releases/tag/v2.0.0) 已发布限定范围的源码版本（标签指向 `6cdf88a`）；随后 TCP_NODELAY 与 16 KiB 读取窗口经 [PR #70](https://github.com/Yjjvae/pulsegate/pull/70) 合入主线 `837c6f0`。[v2.0.0 技术复盘](release-v2.0.md)记录实际范围和未完成事项，[v2 后续路线](roadmap-v2.md)为设计提案。下文“下一步”和“主线状态”保留当时的历史交接快照，其中未发布、未合入和待执行表述不代表当前进度；正式验收仍以[现行 A/T 验收计划](acceptance-plan.md)为准。

## 下一步 · A 与 T 并行

[验收计划 #54](https://github.com/Yjjvae/pulsegate/pull/54) 已合入 `cda250d`。后续 [PR #55](https://github.com/Yjjvae/pulsegate/pull/55) 明确了[双线分工](acceptance-plan.md)，两线从 `a04bf98` 建立初始对照。版本号为计划目标，尚未发布。

- **A 线（部署与验收）** 负责 v2.0。[A0 首轮记录](benchmarks/a0-acceptance-baseline.md)锁定候选 `b7c5102`，历史 Redmine 匿名测试工单回读预检和文档复审见 [PR #56](https://github.com/Yjjvae/pulsegate/pull/56)。**A1 通过（独立复审）**：[WSL 正确性及拥挤环境参考](benchmarks/a1-wsl-local-baseline.md)四套 CTest 共 647 次测试通过；[ECS 同机回归和性能验收](benchmarks/a1-ecs-baseline.md)的 96 轮代理及 6 轮独立直连均有效，代理共 1,833,896 个逐字节正确完整 200、零 HTTP/正文/传输错误，初末直连中位变化 −0.37%，未触发预设性能复测阈值。默认镜像由构建输入等价的独立 CI 新构建（实际 SHA `1ea7d8d`）完成真实代理冒烟，不是 `b7c5102` 的精确检出或 ECS 新镜像。两次 ECS 镜像尝试失败和准备方案未执行的边界已留证。**A2 通过（独立实证复算）**：[日志复测](benchmarks/a2-logging-cost.md) 26/26 有效；历史 WSL +8.192 ms 尾延迟均值差本轮未复现，候选 info 较 critical 的 CPU 中位增加 4.20 个百分点，完整响应 P99 中位 +0.028 ms。[Redis 开销](benchmarks/a2-redis-cost.md) 18/18 有效（15 计量、3 独立故障），同一 Redis ON 制品运行 OFF/ON 时完整成功吞吐中位 −2.98%、完整 P99 +8.77%、TTFB P99 +98.0%、gateway CPU +24.78 个百分点；默认 64 自然组观察到 busy，受控故障后挂起归零，超时仍可能执行扣减，不自动重试。首次准备失败与全新重试均保留证据，无正式轮次被删，两轴均未触发交替复测，不混入 T 线改动。下一步 **A3.0 部署 CI**，随后 A3 真实业务鉴权、写入、双实例、恢复与共享配额兼容回退、A4 最终发布门禁；尚无 v2.0 发布结论。
- **T 线（核心开发）** 负责 v2.1 性能探索。[T2 候选与 T0/T1 证据追溯](benchmarks/t2-downstream-nodelay.md)：T0 稳定复现约 44 ms，T1 下游 TCP_NODELAY 单变量受控有收益（完整抓包 cohort 未通过，不证明内核唯一根因）。T2 正式候选四套 CTest 663/663、性能 102 + 36 轮有效，4 KiB×100 复用每轮达到 10,000 RPS 且完整 P50 < 10 ms；256 KiB、1 MiB 复用初次和独立整组复测均触发吞吐退化，64 KiB 完整 P50 有取舍。**当前候选不建议合入**，下一步仍是 T2 响应大小/混合工作负载下的写入及单位成功成本定向调查，未开始 T3 或声称达到 30,000 RPS。优化在独立 `perf/*` 分支进行，v2.0 发布前暂缓合入 `main`。影响 v2.0 的正确性修复单独提 PR。

## 主线状态

P0 至 P5 已合入 `main`。P5 对应 [共享限流接口 #48](https://github.com/Yjjvae/pulsegate/pull/48) 和 [Redis + Lua #49](https://github.com/Yjjvae/pulsegate/pull/49)，合并提交分别为 `eb36ed3` 和 `ecbf83e`。尚未发布包含这些变化的新标签。升级前核对[配置迁移](config-migration.md)和[指标口径](metrics.md)。

| 范围 | 合并记录 | 验证入口 |
| --- | --- | --- |
| P0–P2 基线、连接池、配置与缓存 | [#39](https://github.com/Yjjvae/pulsegate/pull/39)、[#40](https://github.com/Yjjvae/pulsegate/pull/40) | [P1 复测](benchmarks/p1-proxy-baseline.md)、[P2 对照](benchmarks/p2-proxy-baseline.md) |
| P3 流式响应、DNS 与故障转移 | [#41](https://github.com/Yjjvae/pulsegate/pull/41)、[#42](https://github.com/Yjjvae/pulsegate/pull/42)、[#44](https://github.com/Yjjvae/pulsegate/pull/44)、[#45](https://github.com/Yjjvae/pulsegate/pull/45) | [慢客户端实验](benchmarks/p3-proxy-baseline.md) |
| P4 日志与监控 | [#46](https://github.com/Yjjvae/pulsegate/pull/46)、[#47](https://github.com/Yjjvae/pulsegate/pull/47) | [日志开销](benchmarks/p4-logging.md)、[代理指标](benchmarks/p4-proxy-baseline.md) |
| P5 共享路由配额 | [#48](https://github.com/Yjjvae/pulsegate/pull/48)、[#49](https://github.com/Yjjvae/pulsegate/pull/49) | [双网关与故障降级](benchmarks/p5-redis-quota.md) |

开启访问日志尾延迟及共享检查开销已由[现行 A2 双轴](acceptance-plan.md#a2-cost)复核；对应 T4 是否优化待后续证据，不在 A2 修改产品。历史 D4 使用当时主线网关源码 `7208b23` 做单机发布、回退和[监控与双网关复测](pulsegate-remote-plan.md#d4)，不等于已验收当前主线。D3 工具已通过 [PR #43](https://github.com/Yjjvae/pulsegate/pull/43) 合入主线，D4 可选监控已通过 [PR #52](https://github.com/Yjjvae/pulsegate/pull/52) 合入主线。[D3 演练记录](pulsegate-remote-plan.md#d3)覆盖 P3 镜像和 08B 故障复测，P5 的 Redis 双网关实验使用独立编排。远端独立检出、目录和交接证据按[现行远端规范](pulsegate-remote-plan.md#remote-layout)、[归档字段](pulsegate-remote-plan.md#remote-evidence)。P6/P7 尚未实施，其延期方案仅见[现行验收计划](acceptance-plan.md#deferred-plans)。

[文档整理 #51](https://github.com/Yjjvae/pulsegate/pull/51) 以 `ecbf83e` 为基线。默认 Debug 通过 161/161，启用 Redis 的 Debug 通过 162/162。按[联调步骤](development.md#本地联调)验证了两个上游轮流返回完整正文，默认和双网关 Compose 配置均通过校验。

## 开发与复测

[CI 分流 #53](https://github.com/Yjjvae/pulsegate/pull/53) 的[路径规则](development.md#ci-如何选择检查)已用 #51 的纯文档差异和混合提交回测，分类测试与 actionlint 通过。文档 PR [#56](https://github.com/Yjjvae/pulsegate/pull/56) 已实测轻量分流：最终 [PR CI](https://github.com/Yjjvae/pulsegate/actions/runs/51507306138) 与合入后的 [main CI](https://github.com/Yjjvae/pulsegate/actions/runs/51507535125) 均成功，完整构建和测试按规则跳过；这是路径分流成功证据，不是完整软件回归，也没有量化测量相对全量 CI 的节省耗时。

部署指南的 CI 白名单补充见 [PR #58](https://github.com/Yjjvae/pulsegate/pull/58)。

文档生命周期整理见 [PR #57](https://github.com/Yjjvae/pulsegate/pull/57)。

A1 验收证据归档见 [PR #59](https://github.com/Yjjvae/pulsegate/pull/59)。
A2 验收证据归档见 [PR #60](https://github.com/Yjjvae/pulsegate/pull/60)。
T0–T2 实验证据归档见 [PR #61](https://github.com/Yjjvae/pulsegate/pull/61)。
A3.0 部署 CI 工作见 [PR #62](https://github.com/Yjjvae/pulsegate/pull/62)。

接手检查、构建、诊断和当前 CI 用法按[项目开发约定](../AGENTS.md)与[开发指南](development.md)，主线变更以[变更记录](../CHANGELOG.md)为准。避免在交接文档中复制命令和验收规则，现行计划更新后仍以相应唯一入口为准。

<a id="regression-history"></a>

## 历史阶段验证证据

以下按[历史重构计划](refactoring-plan.md)编号留存 P0–P5 阶段的当时执行记录；后续各 PR 标题所列测试数量、工具路径与提交号均属于其当时环境，不是当前工作树测试结果，也不代表对应工作尚未完成。

早期复测使用本地分支 `codex/proxy-p0-p2` 中的提交。该分支不随新克隆提供。P0 工具与旧实现用 `b852b41`，P1 修复用 `a6a13b4`，配置迁移用 `2a218d9`，示例拆分后用 `46d84d7`。这些提交从同一工作区拆出，原始测量时的版本以报告为准。PR 06 对应 `cbab14f`。PR 05 后的代码在 WSL 上复验 Debug、ASan/UBSan、TSan 各 132/132，Go 压测工具单测通过。

## 重现与比较

当时的功能复现及验收对照见 [P0 故障记录](benchmarks/p0-proxy-baseline.md)、[P1 历史验收条件](refactoring-plan.md#p1-historical) 和 [P1 复测报告](benchmarks/p1-proxy-baseline.md)。P0 close 组 200、502、200、502 仅两次请求实际抵达上游；正常排队对照中的 B 约 278 ms 完成。截断后的第二次正常应答由 P1 测试验证；不要拿每次都截断的诊断脚本代替该断言。完整 503、截断 200 与状态/传输归因的历史复现及修复证据见 PR 02、03 下文。

现行 Release 复现及压测命令由[开发指南](development.md#release-与性能复测)和[压测说明](../benchmarks/README.md)维护；历史诊断读数以 replies、upstream、access、metrics 为线索，脚本退出 0 不等于回归通过，自动验收使用 CTest。

## PR 02 · 连接复用与等待队列（2026-12-14 本地验证）

先加测试，在旧实现确认以下失败，再修复。未添加自动重试，代理的缓冲和流式路径都保留了残留字节检查。

| 回归 | 旧实现 | 修复后 |
|---|---|---|
| [响应解析器](../tests/unit/http_response_parser_test.cpp) | 定长正文完整且带 `Connection: close` 时 `reusable()` 返回 true | 按 HTTP/1.0 和 1.1 判定持久性，所有 Connection 字段中 close 优先。覆盖大小写、逗号列表、chunked、HEAD、EOF |
| [单槽池](../tests/unit/upstream_pool_test.cpp) | A 丢弃或析构后，已排队的 B、C 均未获租约 | 归还、丢弃和析构在池 strand 上统一处理，依次发给 B、C。用下一次成功获取验证容量恢复 |
| 停机 | A 持有租约，B、C 排队，停机后申请 D，回调序列为 ACCD | 完成时按值持有等待者，避免删队首后引用失效。序列为 ABCD，B、C、D 各取消一次。另覆盖先归还后停机和超时后迟归还 |
| [双 worker 回环](../tests/integration/async_http_server_test.cpp) | close 只有 2 条业务连接。首次截断后等待者 3 秒超时 | close 和复用均 4 次完整 200，分别 4 条和 1 条连接。用队列满的拒绝响应确认已有等待者，再截断 A，等待者在新连接上收到完整 200 |

- 定向 Debug 59/59。Debug、ASan/UBSan、TSan 各 133/133。上述三个回环场景各重复 30 次，90/90。沙箱内打开套接字返回 EPERM，回环验证在允许本机套接字的环境执行。
- 请求解析器的 libFuzzer 目标仅回放仓库固定样本 `tests/testdata/http/seed.txt`。沙箱内 LeakSanitizer 退出检查受限，沙箱外重跑退出码为 0。
- 显式指定当前 Release 跑完六组诊断，二进制 SHA-256 为 `ca1cd1a23af53566caa0ede059ae300a37babf7e127151ad7627866abfa259e0`。close 和复用与回环计数一致。Python 的 truncated 对两次请求都截断，B 已在另一条连接到达上游，约 278 ms 后读到不完整正文。第二次正常应答由 CTest 验证。
- PR 02 完成时，完整 503 仍记录为 200 和 2xx，截断仍计上游成功。以下为 PR 03 修复结果。

## PR 03 · 状态和失败归因（2026-12-14 本地验证）

[流式转发](../src/http/reverse_proxy.cpp) 分别保留上游状态、下游发头结果、传输结局与复用条件。[Session](../src/http/http_server.cpp) 用实际状态记录 HTTP 指标和访问日志。日志增加 `outcome`，同时写入选定的 `upstream`。未选定端点时日志中的上游为空。开始写头后不再补发错误响应。写头未正常完成时以 0 表示没有确认发出的状态码。

| 回归 | 修复前失败证据 | 修复后的行为 |
|---|---|---|
| 完整 503 | 客户端 503，日志 200，指标 2xx | 客户端和日志 503，HTTP 5xx，日志 complete。传输完整仍计上游 result=success。是否记健康和熔断失败由 count_5xx_as_health_failure 控制 |
| 发头后断开或超时 | 保留 200 却记上游成功 | 保留 200，分别记 truncated 或 timeout，关闭流、丢弃租约。发头前超时返回 504 |
| 下游最后一块写失败 | 仍计上游成功 | 记录 downstream_cancelled，健康计数保持不变。另用真实客户端在收到头后重置连接验证 |
| 发头后抛出异常 | 200 后读到额外字节，日志 500，测试在 10 秒超时 | 直接关闭并记 200 和 local_error，不惩罚上游 |
| 本地拒绝 | 并发上限拒绝缺少上游结果指标 | 过载、健康摘除和熔断拒绝分别记 overloaded、no_healthy_upstream 和 circuit_open |
| 半开探测 | 一次失败重新打开后，迟到成功将熔断器误关 | 获准请求携带熔断器的代次，旧结果不能更改新状态或归还新探测名额。正常结算后解除兜底，提前退出按中性结果释放 |

- Debug 定向 71/71，Debug、ASan/UBSan、TSan 全量各 140/140。8 个回环场景各重复 30 次，240/240。Compose 配置检查通过。无需修改现有配置。监控查询应区分 HTTP 状态和传输结果，原来只查 failure 的查询会漏掉细分原因。
- Release SHA-256 为 `2502a2c0a9a0236e4b2d50dc359549396673b50d6749c033e2527447b7924203`。显式选择当前二进制跑完六组诊断。close 与 reuse 都收到 4 个完整 200。truncated 的两次不完整响应都记为 truncated。breaker 场景前两次是完整 503，后两次为 no_healthy_upstream，熔断器仍关闭。独立的熔断回环测试将健康摘除阈值设得比熔断阈值高，验证 circuit_open 和 Retry-After。
- 重复回归命令如下。

  ```bash
  ctest --preset debug --no-tests=error --output-on-failure --timeout 15 --repeat until-fail:30 \
    -R 'Complete503|StreamingFailures|CancelledFinal|ClientResetDuring|ExceptionAfterHeader|TruncatedResponseFrees|ReusesAnEligible|OpensFresh'
  ```

## P2 · PR 04 配置入口（2026-12-14 本地验证）

- [配置迁移](config-migration.md)列出全部旧参数、三个废弃字段、默认值和回退方式。默认配置与 YAML 共用校验及唯一装配函数，检查模式在装配前退出。该阶段仅日志支持 SIGHUP 动态发布。压测脚本本来就用 YAML 启动，保留工具版本，未改 P0 或 P1 数据。
- 先加测试。旧实现的两项配置单测和 CLI 测试失败，原因包括废弃字段被接受、配置上限超过解析器、全局限流无效和缺少检查模式。修复后 `ctest --preset debug -R 'Config(Cli|Loader|Manager)Test' --repeat until-fail:10` 通过 60/60。Debug、ASan/UBSan、TSan 全量各 143/143。CLI 测试覆盖已占用端口、上游零连接、不同来源 IP、转发原路径与查询串、连续重载和 SIGTERM 停机。
- Release SHA-256 为 `1f037cca37e0a346b600891a551eb428a022d6a7d82a945167991bf39bafddfe`。显式指定当前二进制复测六组诊断，close 和 reuse 分别用 4 和 1 条连接，完整 503 和截断归因与 P1 一致。P0、P1 保存的各 24 份压测 YAML 均通过检查。完整 P2 性能复测留到 PR 06 后。
- 本机 Docker 未安装 Buildx，mock 镜像改为分步复制和设置 0555 权限。独立项目使用回环随机端口验证容器配置，旧演示停 A 后出现 502。将演示中缺失服务名的 DNS 回退限制在容器内，外部域名需移除此覆盖。最终日志确认前四次 A、B、A、B，停 A 后等待 8 秒，随后 8 次均为 B 的完整 200。临时容器与网络已清理。过程见[技术复盘](incident-reviews.md)。此处没有修改网关的探测调度器。

## P2 · PR 05 可选示例（2026-12-14 本地验证）

- [构建迁移](config-migration.md)和[示例验证](development.md#同步服务器与静态文件示例)说明新目标与路径。先加 CMake 断言，旧配置报出 1 个默认示例目标和 4 处源文件依赖。9 个源文件、头文件与测试原样迁入 examples。静态文件线程池随组件迁移，配置重载线程池保留。
- 默认 Debug 132/132。单独的 build/examples 开启示例与警告即错误，Debug 全量 143/143，其中 examples 标签 11/11。ASan/UBSan、TSan 分别开启示例后全量各 143/143，验证后恢复两个预设的本地选项为 OFF。旧目录可能残留同步二进制，当前目标以 CMake 为准。
- Release 关闭测试、开启示例，单独构建同步程序和静态文件库成功，未引入 GoogleTest。手动启动 Debug 同步程序，随机端口 GET /health 返回 200 及 `hello world\n`。CI 的 GCC 关闭示例，Clang、两套 Sanitizer 和 clang-tidy 开启示例，尚未运行远程 CI。
- 另用只含 Dockerfile 编译阶段所复制的工程文件的临时目录，指定本地同版本 yaml-cpp 源码，默认 Release 构建成功。显式指定该 PULSEGATE_BIN 跑六组诊断，客户端状态与正文、上游连接数、访问日志状态与 outcome 均同 PR 04。
- Docker 构建上下文排除 examples。首次直接拉取 yaml-cpp 卡住，构建时传入 HTTPS_PROXY 后成功。本地 Compose 独立项目通过配置检查，前四次请求按 A、B、A、B 分配，停 A 等 8 秒后连续 8 次均为 B 的完整 200。临时容器和网络已清理。

## P2 · PR 06 移除响应缓存（2026-12-15 本地验证）

- 在 `28fe95e` 上先补测试，7 项定向 CTest 在旧实现失败。旧路由会复用第一次 GET 的结果，日志和指标仍带缓存字段，旧 CLI 还建议迁往缓存 YAML。现在启动和检查都拒绝旧字段，上一版示例准确报出 `routes[1].cache`。迁移后同一 URL 连续收到上游生成的 1、2。见[迁移说明](config-migration.md#pr-06-移除响应缓存)及[技术复盘](incident-reviews.md)。
- 删除 ResponseCache、路由缓存分支、请求上下文缓存状态和两组指标。普通代理请求走 forward，HEAD 仍走 execute。两条路径都过滤上游 X-Cache，标准 Cache-Control 仍保留。P3 还需处理解析器累积正文的内存问题。
- 默认 Debug、ASan/UBSan、TSan 各 129/129，示例开启的 Debug 140/140。相比 PR 05 移除 6 项缓存专属测试，增加 3 项配置、日志和 HEAD 测试，并改写路由和代理用例。8 项定向测试重复 10 次通过 80/80。
- Release 显式指定当前 PULSEGATE_BIN，六组诊断保留 P1 的复用与失败归因，P0、P1 的 48 份试验 YAML 均通过检查。独立 Compose 项目连续请求 /api/item，前四次 A、B、A、B，停 A 等 8 秒后八次均为 B 的完整 200。验证无 X-Cache、缓存日志字段及缓存指标后清理临时容器和网络。未执行远端部署或远程 CI。
- [P2 基线](benchmarks/p2-proxy-baseline.md)包含 3 轮直连与 24 轮代理。代理合计 388,783 个完整 200，无 HTTP、正文或传输错误。4 KiB 复用 2,145.17 RPS，1 MiB 复用 108.38 RPS、峰值 RSS 中位数 248.38 MiB。P3 需结合当天对照与应用层在途数据分析。

## P3 · PR 07 和 PR 08 有界响应转发（2026-12-15 本地验证）

- 基于 `cbab14f`，本次验证使用工作区改动。先复现四个失败，分别为大 chunk 的部分正文无法消费、累计超限要等数据到齐、204 和 304 多发分块编码、事务总期限不能唤醒下游写操作。配置和在途指标也先用失败测试确认旧行为。详细过程见[技术复盘](incident-reviews.md)。
- PR 07 增加 `HttpResponseParser::next`，将最终响应头、正文片段、消息结束分开。独立统计累计解码量，分段处理 chunk 正文及其 CRLF。兼容的 `parse` 仍可收集完整正文。定长、单个大 chunk、EOF 三种 1 MiB 正文均通过 1 KiB 窗口校验。
- PR 08 合并代理路径，默认每次最多读 8 KiB。等待下游写完才继续读，HEAD、204、304 不发送任何正文帧。请求体仍有界完整读入。没有引入额外写队列或高低水位机制。
- 新增 `upstreams[].downstream_write_timeout_ms`，默认 5000 毫秒，修改需重启。单次写或总期限在写入中到期时记录 `downstream_timeout` 并丢弃租约，上游健康与熔断均按中性结算。客户端主动断开及两种超时都用单槽池验证后续请求。进程用例在首字节后发送 SIGTERM，确认宽限期后两端关闭。
- 默认 Debug、ASan/UBSan、TSan 分别通过 137/137，启用示例与警告即错误的 Debug 通过 148/148。11 项定向测试各重复 10 次通过。加强断开断言后再次全量验证，并对客户端断开和进程测试各重复 10 次。Go 负载工具单测通过，P0 至 P3 共 96 份压测 YAML 均通过当前 Release 的配置检查。独立本机 Compose 前四次为 A、B、A、B，停止 A 等 8 秒后连续八次由 B 返回完整 200，临时容器和网络已清理。未运行远端 CI 或部署。
- [P3 压测与复现记录](benchmarks/p3-proxy-baseline.md)包含六组诊断、27 轮主实验和 P2/P3 同机交替对照。24 轮代理共 406,142 个完整 200，零错误。100 并发下待写正文帧峰值最高 459,200 字节，历史版本缺少该指标时标为 null。1 MiB 复用交替对照中，P2 和 P3 各两轮的平均峰值 RSS 分别为 233.32 和 9.50 MiB。

## PR 08A · DNS 等待期限（2026-12-16 本地验证）

- 起点为 `main` 的 `1057242`。此前计划 PR 01 至 05 合入 [#39](https://github.com/Yjjvae/pulsegate/pull/39)，PR 06 至 08 分别合入 [#40](https://github.com/Yjjvae/pulsegate/pull/40)、[#41](https://github.com/Yjjvae/pulsegate/pull/41)、[#42](https://github.com/Yjjvae/pulsegate/pull/42)。
- 旧实现两项失败测试均在等待 1 秒后仍未完成 100 毫秒期限的动作。现在 DNS 完成和取消在调用方 strand 上竞争一次唤醒，代理、探测可以在系统解析返回前释放资源。后台解析仍可能占用线程。见[复盘](incident-reviews.md#pr-08a)。
- Linux 本地 Debug、ASan/UBSan、TSan 各 142/142。定向复测用 `ctest --preset debug -R DnsDeadlineTest --repeat until-fail:20 --output-on-failure --no-tests=error`，五项各 20 次通过。未改配置、添加自动重试或部署到云端。
- 本机 Docker 对照中，给失败的 upstream-a 系统解析增加 5.5 秒延迟，P3 的 504 用时 5.502 秒，修复后 2.001 秒，之后 B 连续 16 次完整 200。故障初期复用失效连接产生的 502 仍需单独处理。

## PR 08B · 故障转移（2026-12-16 本地验证）

- 基于 PR 08A 的 `c9cffc1`。原版本在首批五项测试中有四项失败。补上 GET、HEAD 发头前的一次切换，独立结算两端状态，共享总期限及全局准入。没有备用端点时保留首次传输错误。
- Debug、ASan/UBSan、TSan 各 149/149。七项切换测试在 Debug 下各重复 20 次通过。复测用 `ctest --preset debug -R Failover --repeat until-fail:20 --output-on-failure --no-tests=error`。并发测试先等访问日志再核对指标。
- 本地 Docker 停 A 后，普通场景 15 次、慢 DNS 场景 19 次均由 B 返回完整 200。调整 Compose 冒烟，在停机中、停止后立即、等待健康检查后检查状态及完整正文。本地执行的 56 次业务请求均为完整 200，该轮验证仅在本地执行。见[复盘](incident-reviews.md#pr-08b)。

## P4 · PR 09 访问日志（2026-12-16 本地验证）

- 以 PR 08B 的 `b04b6be` 为起点。先补三项测试，旧版五项日志测试中两项失败。直接调用会保留查询参数，热更新还会改变排队记录的格式。现在按提交时配置过滤和格式化，spdlog 独立线程池负责排队和写出。队满丢新，保留每次提交的返回值和现有指标。
- Debug、ASan/UBSan、TSan 各 152/152。用 `ctest --preset debug -R 'AsyncLoggerTest|ConfigCliTest' --repeat until-fail:20 --output-on-failure --no-tests=error` 复测 120/120。Go 工具单测通过。Release 复跑六组代理诊断，本地 Compose 停 A 的 56 次业务请求均返回完整 200，已清理演练容器和网络。
- 见[访问日志性能对照](benchmarks/p4-logging.md)及[慢输出复盘](incident-reviews.md#pr-09)。开启日志的 4 KiB 复用对照中，四轮 P99 的均值增加约 8.19 ms。当时建议在独立机器复核；现已按 [A2-L](benchmarks/a2-logging-cost.md) 完成同机复测，原 WSL 约 +8.19 ms 的均值差本轮未复现，适用范围及资源成本另见该报告，不是当前合入旧 PR 的待办。

## P4 · PR 10 代理指标（2026-12-17）

- 基于 PR 09 的 `cc1cebc`，实现提交 `9b35c95`。先补的三个回环测试均在旧实现失败。现在计量真实入队、TCP 新建连接和整个代理调用。prometheus-cpp core 统一输出限流、就绪状态与原有指标。升级时按[迁移表](metrics.md)区分建连直方图的新旧数据。
- Debug、ASan/UBSan、TSan 各 155/155。16 项定向测试各重复 10 次通过。单槽回环后端验证 16 次代理请求、15 次等待、一次业务建连，独立解析器并发抓取 60 次。Compose 停上游冒烟 56 次完整 200，A 和 B 各一次成功建连，等待人数归零。见[技术复盘](incident-reviews.md#pr-10)。
- [P4 代理报告](benchmarks/p4-proxy-baseline.md)记录新旧版本构建、镜像、交替对照和完整基线。24 轮代理获得 393,423 个完整 200。1 MiB 复用吞吐低于 P3 历史记录，同机交替运行原版 P3 与 P4 分别为 103.74 和 104.49 请求/秒。没有改动远程部署。

## P5 · PR 11 共享路由限流接口

- 起点 `fb9486e`。旧版测试复现了显式启用共享限流被静默忽略。新增 `routes[].shared_rate_limit`，默认关闭，属于静态配置。PR 11 的 CLI 未编入共享后端，检查和启动均拒绝启用。路由测试注入异步检查，验证本地拒绝优先、配额耗尽 429、异常 503、本地降级和调用方取消。见[复盘](incident-reviews.md#pr-11)。
- Debug、ASan/UBSan、TSan 各 161/161。用 `ctest --preset debug -R 'SharedLimit|ConfigManagerTest|ConfigCliTest' --repeat until-fail:20 --output-on-failure` 复测 160/160。当前 Debug 检查 227 份历史压测 YAML，通过六组回环诊断。未运行跨实例实验。

## P5 · [PR 12（#49）](https://github.com/Yjjvae/pulsegate/pull/49) Redis + Lua

- 基于 [PR 11（#48）](https://github.com/Yjjvae/pulsegate/pull/48) 的 `2c1c250`，分支 `codex/pr12-redis-quota`。先复现三组启动失败，再接入异步单次 EVAL。默认关闭，配置变更需重启。见[技术复盘](incident-reviews.md#pr-12)。
- 默认 Debug 161/161。开启 Redis 的 Debug、ASan/UBSan、TSan 各 162/162，六组 Redis 集成场景在各构建下再连续通过三轮。Ubuntu 24.04、Boost 1.83 的 Release 也通过这六组。在线构建受 yaml-cpp 下载阻塞，容器实测复用固定版本依赖源码离线编译。
- [双网关实验](benchmarks/p5-redis-quota.md)在 1.9535 秒内放行 7/40，另 33 次为 429。暂停和停止 Redis 时两种策略分别返回 503 和 200，普通代理与健康检查可用。恢复后两台挂起数均为零。

## 合并验证与远端配合

以下为历史合并验证证据；当前 A/T 分工与复测条件以[验收计划](acceptance-plan.md)为准，远端目录与证据字段以[远端规范](pulsegate-remote-plan.md#remote-layout)、[交接归档规范](pulsegate-remote-plan.md#remote-evidence)为准。

- [P1 压测报告](benchmarks/p1-proxy-baseline.md)记录 27 轮复测。24 轮代理合计 399,721 次完整 200，未观察到正文或传输异常。[P2 压测报告](benchmarks/p2-proxy-baseline.md)使用同一组工具和参数。
- P0 的 [27 轮报告](benchmarks/p0-proxy-baseline.md) 及本地 `benchmarks/results/p0-baseline/` 保留。P0 二进制 `build/p0-release/app/pulsegate` 的 SHA-256 为 `89e9140b2efbeb45bf27a7f4c3c21dc2081762a12c93b81b8d7006998ca6b472`。当时两个脚本默认使用该路径；现行复测命令和显式二进制选择统一见[压测说明](../benchmarks/README.md)。
- 远端已完成独立 Linux 检出、Debug、CTest 和 P0、P1 同机复测（见 [ECS 首轮报告](benchmarks/ecs-first-regression.md)）。当时 WSL2 与原生 Linux 分表，P0 的短连接零成功仅是故障证据，P3 性能对照优先用正确的 P1，另留 P2 数据。
