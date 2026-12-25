# A2-Q · ECS 共享限流开销与默认挂起上限

**结论（2026-12-24，独立复审通过）：** 同一 Redis ON 候选制品 OFF/ON 六个正常定量轮次、前后六直连、自然默认 64 三轮及独立受控压力/故障三轮（合计 18/18）均通过预锁证据门槛，未触发交替补测。在当前 4 KiB/100 并发复用负载下，开启共享检查完整吞吐中位降低约 2.98%、完整 P99 增加约 8.77%，但首字节与 CPU 成本明显。默认 64 个挂起槽存在实际 busy，受控故障后槽位归零且业务路径恢复；超时仍可能执行 Redis 配额操作。该结论是 [A2](../acceptance-plan.md#a2-cost) 的第二份单变量对照，不是生产容量/跨实例额度、真实业务回退或 v2.0 发布通过。

## 固定被测对象、统一实验条件

同 [A2-L 的环境、首次失败与全新重试](a2-logging-cost.md#a2-environment)，两轴只串行；Q 的初次安全解包失败在正式测量前，修订只在精确固定依赖档预检后省略四个未用 import-demo 符号链接。故障证据独立保留，本轮所有结果来自同一鲜活新 stage。四阶段均退出 0，总 gate 独立通过。

| 实际输入/制品 | 版本或 SHA-256 |
| --- | --- |
| 产品源码 | Git `b7c5102a864889a047ed6fd205378e381520f161` |
| 固定候选源码归档 | `428bb687bb41a0b17b129dc29fd7e11e7a2c44f9d676926f18462f8008e90360` |
| Gateway（同一个 Redis ON/Release 二进制，OFF 组仅 YAML 关闭检查） | `992861c1495ea4ee0dec2f4f573d5adcb1fac9b0e093c3a169c1c328514e92b1` |
| 私有独立 Go driver 源码 | `41bd27f9b4e8835b2235f71948c6136a40c3c679a4cda3f0c6b9bb112866b78b` |
| 实际 Go driver 二进制 | `fcb4a79a35d590c452ebe682d469289ab518fb415a8fe7bed7ab00901803a6a6` |
| Prepare/stage 工具 | `0f9ea2dcafa743fd1e7258ded8a942edf4372fcbb0c65791984470e2f03017a1` |
| Trial 工具 | `f8cf017d0472ff9bb5acb29538cdde8fa9f5b8ea27bf232bc52fb6667f886f0c` |
| 锁定协议 | `22af3b08b7e522db0bac99beb9e16f7b3d43090ef95cc3c1a5302443ea8641c8` |
| Redis 服务 ELF | `a6bdf871195a716282f1d57bd31022664e0d457897c3ee2fe0d7e7dc2d7b92b7` |
| Redis 私有启动 wrapper | `d9c595389c2272cc89cdea8da54d748303a8d664479818cffc3f2cccde34ec34` |
| Redis 私有 glibc 2.39 loader | `f71b2e91eeb83b69f3ab1b68cb85e1092fcf7c722782f26c4621e6b4d1e0c978` |
| Redis runtime 清单（39 文件） | `50646d662d2d2e4e3ee9fe5a14df1432f1405ef200554ed4d428213409b2c22e` |
| Redis 私有 runtime 转移包（含校验来源） | `be9435e5db1010707be4524868791e7e2397dfeb0f0cb06cc04a5f76a52c7c34` |

CMake/Ninja 全新离线 Release 独立构建，`PULSEGATE_ENABLE_REDIS=ON`、tests/examples/sanitizers OFF，FetchContent fully disconnected，固定 yaml-cpp、spdlog、prometheus-cpp（SHA 见 L，共用认证归档），Go test/build `-p 1`、C++ 构建最大三 job。实际 Python 13 项合成测试、Go 小测/编译、实际 1 客户端 OFF/ON 100ms 暖机/400ms 预检（精确正文及 Redis EVAL/指标）通过；预检不是正式性能样本，未重跑完整产品 CTest。

Redis 系 Ubuntu Noble 官方 amd64 `5:7.0.15-1ubuntu0.24.04.6`，真实运行 `7.0.15`（jemalloc 5.3.0、64 bit）。验 3 套签名 Release、6 个签名索引 SHA 及 17 个下载包的 SHA/字节/版本，离线私有提取并在目标 rootfs 上核 wrapper、ELF、glibc 2.39 loader 与所有实际动态依赖（server/CLI 解析至私有 runtime/lib）；无系统 apt 安装或替换宿主库。完整私有来源证据已保留，不能将这次 Redis 7.0.15 冒充 [P5 双网关](p5-redis-quota.md) 的 7.4 Alpine 或 [A1 WSL](a1-wsl-local-baseline.md) 的 8.0.5。

固定 4 workers/100 闭环客户端、4096 B 确定性正文、上游复用、GET /proxy/bench、1 上游、pool max100、日志 critical，暖机 5s/采样 15s（含在途结算）。每轮全新私有 namespace、fixture/gateway（direct 无 gateway）、Redis 实例（单 I/O 线程、64 MiB noeviction、无持久化/daemon，回环临时端口、独立数据目录）；无旧生产 Redis、不接触真实配额。OFF/ON 均使用相同 Redis ON 制品、相同 Redis 和 router，本地和共享 rate/burst 均为 1,000,000、`failure_policy: reject`、`timeout_ms: 1000`、`max_pending: 128`。正常组除实际分配的回环端口，仅切 `shared_rate_limit.enabled` false/true；次要 natural64 唯一省略 `max_pending`（默认 64）。每轮实际 YAML 与独立精确模板核验、归一化 hash + common hash 跨轮一致。Q 专用驱动支持配置共享检查和精确非200正文，不用 L/A1 驱动吞吐作横向对照。统一阶段顺序事前冻结：

- direct-before 三轮；OFF, ON, ON, OFF, OFF, ON（各三轮）；natural64 三轮；direct-after 三轮；另 3 个独立 fault64 短波，不纳入正常成本。
- 初始、暖机完全结算后、采样完全结算后三次在计量外读取原始 /metrics、Redis INFO ALL；用**同一持久观测连接**在初始快照前已建连，窗口中无额外 INFO TCP 建连。暖机与采样分别计 EVAL 数、Redis accepted connection、网关 shared/local 结果与 duration bucket、样本数及实际完整正文/fixture 业务，pending 起末均为零。正常组没有持续抓取，因此正常峰值 pending 是 N/A，不是零，只有另行受控压力采样给出峰值。
- 前后 direct 绝对中位 RPS 漂移 ≥10% 或完整 P99 ≥20% 且对应有效范围完全分离，或组内 RPS 极差/中位 ≥20% 判证据不稳；按 A1 预锁 OFF→ON 主比较 RPS 中位下降 ≥5% 且低于 OFF 全部有效轮最小值、或完整 P99 中位上涨 ≥10% 且高于 OFF 全部有效轮最大值，才触发最多一次完整交替复测 + direct 后控制（保留初批，预算足够才运行，不择优）。不因稳定的开销自动阻断发布。

## 正常共享检查与次要自然64逐轮数据

完整/TTFB ms 分位只含逐字节正确 200；RPS 只计同样成功，采样含最后在途请求结算。网关和 Redis CPU 独立 `100%=1 核`，RSS 为各进程 VmHWM（含 warmup）；direct 的主资源覆盖 load+fixture，不能直接与代理 CPU/RSS 相减。fixture 新连接是首次业务使用计数窗口增量，不代表 Redis/TCP 建连；Redis accepted connection 从实测 INFO 计量增量另列。峰值在途写帧不是总缓冲占用。只有自然64 的精确完整 503（共享不可用正文）为次要轴预期观察，其余任何非预期响应、正文或传输异常都是失效门槛，绝不归入正常成功。

| 轮 | 完整200 | busy503 | RPS | 完整P50/P99 ms | TTFB P50/P99 ms | 主/Redis CPU% | 主/Redis RSS KiB | fixture新连接 | Redis连接 | 帧峰B |
| --- | --- | --- | --- | --- | --- | --- | --- | --- | --- | --- |
| direct-before-1 | 640,658 | N/A | 42703.69 | 2.030 / 7.644 | 2.010 / 7.272 | 379.94 / 0.20 | 50,864 / 12,588 | 100 | 0 | N/A |
| direct-before-2 | 649,381 | N/A | 43285.31 | 1.998 / 7.700 | 1.978 / 7.284 | 377.67 / 0.13 | 50,016 / 12,584 | 100 | 0 | N/A |
| direct-before-3 | 651,473 | N/A | 43425.10 | 1.997 / 7.454 | 1.977 / 7.089 | 379.68 / 0.13 | 49,956 / 12,572 | 100 | 0 | N/A |
| off-1 | 33,401 | 0 | 2220.46 | 44.051 / 51.776 | 1.634 / 5.810 | 46.87 / 0.07 | 9,980 / 12,616 | 17,811 | 0 | 94,392 |
| on-1 | 32,486 | 0 | 2159.04 | 44.159 / 56.397 | 2.509 / 13.272 | 71.51 / 14.95 | 10,856 / 18,872 | 13,911 | 32,486 | 90,288 |
| on-2 | 32,250 | 0 | 2143.28 | 44.484 / 57.308 | 2.778 / 13.264 | 71.64 / 14.89 | 11,756 / 17,104 | 14,741 | 32,250 | 119,016 |
| off-2 | 33,309 | 0 | 2214.36 | 44.057 / 51.852 | 1.554 / 6.698 | 46.73 / 0.07 | 10,708 / 12,528 | 17,494 | 0 | 160,056 |
| off-3 | 33,255 | 0 | 2211.85 | 44.063 / 51.857 | 1.636 / 7.113 | 46.62 / 0.13 | 10,236 / 12,672 | 17,564 | 0 | 106,704 |
| on-3 | 32,332 | 0 | 2148.27 | 47.178 / 56.033 | 2.747 / 11.428 | 68.30 / 14.22 | 10,844 / 16,084 | 14,361 | 32,332 | 114,912 |
| natural64-1 | 32,279 | 52 | 2145.28 | 47.190 / 56.062 | 2.746 / 12.143 | 68.59 / 14.29 | 10,744 / 20,180 | 14,859 | 32,279 | 123,120 |
| natural64-2 | 32,663 | 0 | 2170.78 | 44.173 / 52.520 | 2.500 / 10.235 | 68.92 / 14.29 | 10,820 / 19,128 | 13,865 | 32,663 | 86,184 |
| natural64-3 | 32,416 | 103 | 2156.68 | 44.300 / 55.687 | 2.603 / 11.023 | 68.46 / 14.37 | 10,584 / 16,816 | 14,038 | 32,416 | 69,768 |
| direct-after-1 | 702,634 | N/A | 46835.62 | 1.870 / 6.793 | 1.852 / 6.425 | 381.01 / 0.07 | 50,556 / 12,428 | 100 | 0 | N/A |
| direct-after-2 | 701,310 | N/A | 46747.47 | 1.872 / 6.863 | 1.854 / 6.427 | 380.15 / 0.13 | 51,156 / 12,668 | 100 | 0 | N/A |
| direct-after-3 | 701,101 | N/A | 46733.88 | 1.873 / 6.699 | 1.855 / 6.319 | 380.42 / 0.07 | 50,820 / 12,776 | 100 | 0 | N/A |

组内各三轮；RPS 和完整 P99 为中位 [最小–最大]，其余为中位。

| 组 | RPS | 完整P50 ms | 完整P99 ms | TTFB P50/P99 ms | 主/Redis CPU% | 主/Redis RSS KiB | fixture新连接 |
| --- | --- | --- | --- | --- | --- | --- | --- |
| direct-before | 43285.31 [42703.69–43425.10] | 1.998 | 7.644 [7.454–7.700] | 1.978 / 7.272 | 379.677 / 0.133 | 50,016 / 12,584 | 100 |
| off | 2214.36 [2211.85–2220.46] | 44.057 | 51.852 [51.776–51.857] | 1.634 / 6.698 | 46.735 / 0.066 | 10,236 / 12,616 | 17,564 |
| on | 2148.27 [2143.28–2159.04] | 44.484 | 56.397 [56.033–57.308] | 2.747 / 13.264 | 71.512 / 14.887 | 10,856 / 17,104 | 14,361 |
| natural64 | 2156.68 [2145.28–2170.78] | 44.300 | 55.687 [52.520–56.062] | 2.603 / 11.023 | 68.587 / 14.289 | 10,744 / 19,128 | 14,038 |
| direct-after | 46747.47 [46733.88–46835.62] | 1.872 | 6.793 [6.699–6.863] | 1.854 / 6.425 | 380.416 / 0.067 | 50,820 / 12,668 | 100 |

初/末 direct 中位成功 RPS 43,285.311→46,747.470（+8.00%），完整 P99 7.644→6.793 ms（−11.13%）。存在环境漂移但尚低于事前锁定 10%/20%；无该规则触发，全部同版组重复宽度也合格。正常 OFF/ON 六轮测量成功 99,965/97,068、暖机 33,126/32,281（合计 262,440 次），逐字节/全响应校验、fixture 业务计数一致。OFF 两窗口 EVAL、Redis 新建连接、共享 outcome/duration 全 0；ON 每个窗口 EVAL calls = Redis accepted connections = 共享 allowed = 共享 duration_count = 完整 200 = fixture 请求 = attempts，采样 97,068，暖机+采样 129,349，全程无 Redis reject/failed calls/错误回复或共享 busy/timeout/rejected/error/fallback、无本地 429、无传输/正文错误，起末 pending=0。正常 ON 实际每次检查一条 Redis 建连证据，不是按 TCP 包数猜测。

OFF→ON 成功 RPS 中位 2214.357→2148.273（−2.984%）、完整 P50 44.057→44.484 ms、完整 P99 51.852→56.397 ms（+8.765%），未触发 A1 复测门槛。TTFB P50 1.634→2.747 ms（+68.1%）、P99 6.698→13.264 ms（+98.0%），显示请求前段开销不可忽略。Gateway CPU 46.735→71.512%（+24.78 个百分点）、RSS 10,236→10,856 KiB；独立 Redis CPU 约 0.066→14.887%，RSS 12,616→17,104 KiB。同机虽然满足锁定稳定门槛，仍不宣称把全部变化排他归因于某个内部子阶段。

### Redis 服务端与 Gateway 共享检查耗时

| 轮 | EVAL数 | 共享计时数 | EVAL均值 μs | 网关检查均值 μs | 均值差 μs | 网关P99桶上界 μs |
| --- | --- | --- | --- | --- | --- | --- |
| on-1 | 32,486 | 32,486 | 16.726 | 1271.575 | 1254.849 | 5,000.0 |
| on-2 | 32,250 | 32,250 | 16.697 | 1377.316 | 1360.619 | 5,000.0 |
| on-3 | 32,332 | 32,332 | 16.299 | 1319.927 | 1303.628 | 5,000.0 |

ON 三轮采样 EVAL 服务端均值 16.299–16.726 μs，网关检查均值 1271.575–1377.316 μs，各轮均值之差 1254.849–1360.619 μs（两者计数一致）；网关完整共享检查计时包括建连、发送和等待请求、Lua、解析、调度等，也可能包含地址解析；本轮使用数值回环地址，未单独拆分计时，不能断言实际 DNS 网络查询或将均值差认作单独 TCP connect。网关 P99 的 5000 μs 为命中累积 histogram bucket 的上界，不是精确 P99，也没有 Redis 服务端单请求 P99；不要将两个端到端分位数相减解释单请求耗时。后续 T4 如需归因，增加分段计时及单变量连接复用诊断；量化收益与连接生命周期、取消、配额语义后再决定实现。不因 timeout 自动重试，防止重复扣减。

## 默认 64：自然负载与受控故障分开

natural64 三轮成功数 32,279/32,663/32,416（采样合计 97,358）；忙满（精确 503）分别 52/0/103（采样 155，尝试 97,513），暖机忙满 545/507/497（1549，暖机完整 200 为 32,211），实际证明自然正常负载下也会 busy；其它共享错误、超时、拒绝及降级为 0。采样成功延迟只基于放行请求，不能与正常 OFF/ON 当成等价容量比较。没有持续 pending 采样，起末零不证明中间峰值为零。

三次独立 fault64 场景（同批独立放行 gate，不并入正常吞吐统计）：各以全新 gateway/Redis、默认 64、共享 timeout 1500 ms，验证暂停本次私有 Redis（SIGSTOP 后确认状态）再同时发起 100 个单次请求。始终在 finally 恢复 SIGCONT。每波结果相同：

| 项目（每个独立波） | 实际结果 |
| --- | --- |
| 业务 fixture（暂停波期间） | 0 |
| sampled pending peak / 起末 pending | 64 / 0、0 |
| 100 个同时释放请求 | 100 个完整 503、精确预期不可用正文 |
| shared 结果 | 64 timeout，36 busy，0 allowed/error/rejected/fallback |
| duration_count / local allowed | 64 / 100 |
| 恢复后 settled INFO | 64 次 EVAL、64 Redis accepted connections；超时不代表服务端未执行或未扣减 |

随后同一轮逐项检验恢复、低额度、断开和重启：

| 场景 | 实际状态及证据（每轮均相同） |
| --- | --- |
| SIGCONT 后恢复共享检查 | 完整 200，新增 allowed=1，pending 起末=0 |
| 极小额度两次请求 | 1 次完整 200、1 次 429 精确限流正文和 Retry-After（1000 s）；shared allowed=1/rejected=1、duration=2、Redis EVAL=2/connection=2 |
| 停止本次 Redis | reject 路由完整 503 精确正文、local 路由完整 200、plain 代理完整 200、livez 200（完整读取，仅状态核验）；shared error=2/fallback=1（fallback 同时算 error）、duration=2、pending=0；不可把 fallback 说成全局配额仍然受控 |
| 启动新的独立 Redis（**状态重置**） | strict 完整 200、allowed=1、pending=0 |
| 全轮累计与退出 | shared allowed=3/rejected=1/error=2/timeout=64/busy=36/fallback=1，duration=70，local allowed=106、rejected/key_capacity=0，fixture 5 次完整业务，gateway/Redis 退出0。 |

三波原始样本、Prometheus 与 INFO 增量、错误响应正文以及实际每轮 PID/退出复核吻合。没有自动回放失败请求；Redis 暂停信号仅施于本次私有子进程。验证的是默认槽位和故障策略下的可观察行为，不是生产持久化状态、真实业务恢复时间或双网关共享配额验收；后者参考 P5 并留 A3 做对应候选/业务验证。

<a id="q-evidence"></a>

## 证据与后续边界

详见 [L/Q 共享证据索引](a2-logging-cost.md#a2-evidence) 中成功及失败独立归档指纹。Q 原始目录 `redis/prepare-result.json`、`redis/evidence/prometheus-demo-omissions.json` 两份精确省略证据、`redis/evidence/*exit.json`、实际 ELF/loader 证据、CMake cache、`redis/preflight/` 含所有 prepare gate/配置及小测；`redis/runtime/SHA256SUMS`、`redis/package-lock.json`、`redis/runtime-manifest.json`、`redis/metadata/` 保留运行依赖和签名链/摘要。实际官方原包与完整签名索引保留在维护者的私有依赖准备材料中，不是仓库附件。每次 Q `redis/results/<trial>/trial-result.json` 连同实际 YAML、driver 原始输出、原始 INFO/Prom、退出/峰值及故障记录完整留存；`redis/measure-result.json` 记录实际 18 轮顺序、初批稳定、`retest_required=false,retest_completed=false,retest_pending=false,complete=true`。实际 normal/自然64 共同归一化 YAML SHA-256 `b4ace167de2de42a5986957d36ca899d8727f727105e8d51799182e3cfa7ef0e`；OFF 与 ON 冻结配置差异核验、临时端口和实际 config 文件分别保存，OFF/ON preflight 为独立配置摘要。复现按 L 页公共协调入口与锁定私有 `redis/docs/benchmarks/a2-redis-cost-protocol.md`、`redis/tools/a2_redis_stage.py prepare | measure`，事前检查 SHA、隔离、真实 Redis runtime 及独占预算，勿将本页统计当可运行工具或在证据归档上直接执行。

**A2 通过（独立实证复算）。** 未触发复测不代表 Redis 零成本；建议 T4 在相同候选或已锁新基线下分段测量、测试连接复用的生命周期和配额正确性，关注 `max_pending`、超时、降级、CPU 余量及故障后重复扣减风险，不调整产品默认或以增加槽位作为发布修复。本轮两轴量化与观察满足 A2 交付，不预判 A3 部署 CI、真实 Redmine 鉴权/写入/双实例/回退和 A4 最新制品/完整发布门禁；A 线不需要等待 T 线优化才推进 A3/A4，发布仍由维护者决定。
