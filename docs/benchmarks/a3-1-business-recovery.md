# A3.1　Redmine 单实例业务子集与故障恢复补验

**结论（2026-12-25，WSL 实测，独立双复审）**：V9 在同一应用的直连/网关入口各完成一次真实工单生命周期及持久化核验，核心业务子集通过；整体运行在真实停机后的探测阶段因 worker 全局期限失败。V10 另行通过单实例真实停机、连接超时、单次精确 503、同容器重启、恢复前后认证读取及**新请求**日志关联专项，无工单业务写入（未重放创建/修改/关闭）。两轮有效证据与失败边界分列。未验证 V9 历史请求的实际应用/网关日志关联、真实浏览器或官方客户端、宿主回环及 SSH 隧道入口、双实例业务切换，故 **A3.1 整体不标记通过**，不等同 A3.2、A3.3 恢复 SLA、A4 或发布通过。

## 1. 版本、部署方式和入口

精确主线 `2c695443a9acc9a338aa02ebf42b1cd8b8c5b55c`（tree `be4a67804c30012baf2462c3efdeb7f232973cc1`，含 [A3.0 部署 CI #62](https://github.com/Yjjvae/pulsegate/pull/62)），177 个 Git blob；源码归档 SHA-256 `f129de943e0d86314e248c77487ca17e2a80bf3ff1c825bde0a6f72b47fcaf13`。两个独立项目按各自冻结输入实际构建默认 Release、Redis OFF，实际运行网关版本 1.0.0、二进制 SHA-256 均为 `93c8cb6d5ef55ac4c6540e4af6139f0368dc8b40d27ef97ffb4f30c7fb45a829`，非 T 线候选。运行镜像 ID 与拓扑证明随私有归档保留。

| 固定应用/工具 | 实际版本 | 固定镜像摘要（sha256）及类型 |
| --- | --- | --- |
| Redmine | 6.1.7.stable | `a5ba55df60dcc189e42bfc5ee47eaa03221c11d499cce4b8600c030dbb7cb8f1`（index） |
| PostgreSQL | 18.7 | `64c8b0d31e4ab6ea665e8426ea406a94bf52de3c05b3a4a8bf713704eefa9328`（index） |
| Python 测试客户端（slim-bookworm） | 3.12.12 amd64 | `2986c55feb36e6cae00fa1fefb454283e4b33f35e75ff8bdd123b134130be301`（linux/amd64 manifest） |

实际 WSL2 x86_64、Docker 29.1.3、Compose 2.40.3+ds1-0ubuntu1。每轮独立四容器（应用、数据库、网关、短时客户端）、独立 internal bridge、IPv4 isolated gateway mode、无任何宿主端口发布。测试 worker 非 root UID 65532、drop ALL capabilities、no-new-privileges、只读根；实际线路、对端、容器状态与镜像均核对。两入口保持同一逻辑 HTTP origin，物理目标分别为应用端口 3000 / 网关端口 8080，客户端同一测试 worker；不经真实浏览器、宿主回环或公网。

应用将原生 `/up` 对应到 [A0 健康别名](a0-acceptance-baseline.md)，启动实证应用 `GET /healthz` 可用；认证读取和独立数据库核对另做，不能以探针推断真实业务。首轮使用 HTTP/1.1 明文、已知长度请求体、应用表单及 API，真实 CSRF、Cookie、登录跳转、字段和持久化检查。未泛化至其他方法或协议。

## 2. 准入失败与修订历史（不作业务通过数据）

| 冻结阶段 | 实际结果与最小修订 |
| --- | --- |
| V6 | 首次 ECS Docker socket 权限拒绝，按维护者要求改 WSL；WSL internal bridge 的实际端口发布值为空而预锁要求回环动态映射，未启动 HTTP/seed；仅清理该次自有资源并核验。未修改宿主权限或放宽隔离。 |
| V7 | 改为同桥、无发布端口的短时 worker；隔离、拓扑及三次 readiness 200 实际通过，但 seed 非零退出，未进入真实工单业务流程、未留可定位失败根因的 raw。 |
| V8b | 依据固定 Redmine entrypoint/Rails 环境合同修正独立执行与 server entrypoint 的密钥环境差异，使用同一标准 `SECRET_KEY_BASE`、安全细分 seed 诊断；真实 seed/Ruby 校验通过，但直连编辑表单字段比较未通过，无工单业务写入。不能把已找到的合同缺陷断言为 V7 唯一原因，亦未记录 V8b 具体失配字段。 |
| V9 | 仅修正 HTML input 换行预处理及 textarea 恰一前导 LF 的语义（Rails 输出与浏览器规范化），保留逐字段精确断言。独立全新运行得到下述核心业务证据；真实停机后的探测仍失败，未继续重启/关联。 |

各有效/失败阶段保持独立，不拼接请求、SQL 或日志，不为失败尝试声明完整通过。V10 另建独立恢复及新读取日志专项；未重做 V9 的业务写入。

## 3. V9：双入口真实工单生命周期通过，整体执行 RC1

独立 seed 19 阶段实际成功（38 份脱敏收据、密钥合同四项布尔证明、Ruby 语法检查均通过），数据库起始仅一条预设测试工单。2026-12-25 WSL 运行约 116.99 s，312/312 Docker 命令退出 0；最终 runner RC1，不能仅以命令退出码代替整体 gate。

| 入口 | 业务 HTTP | 实际业务证据 |
| --- | ---: | --- |
| 直连 | 20（16 GET 200、4 POST 302） | 登录、账户与已知工单 API 读取、创建独立测试工单、编辑/关闭（实际 POST method override），各次 SQL 核对 |
| 网关 | 20（16 GET 200、4 POST 302） | 同等流程及不同工单编号；同 origin 登录跳转、API、字段、关闭及 SQL 一致 |
| 预就绪探测 | 4 GET 200 | 非工单生命周期，单列 |
| 合计 | 44 完整 HTTP，45 transport attempts | 最后第 45 次是停机后的 worker deadline，不是 HTTP 成功 |

四次 POST 每入口为 login/create/update/close（update/close 使用实际 POST+应用方法覆盖，不声称网关已支持直接 PATCH）。两入口各完成三组编辑表单、每组 3 字段精确校验，六组全部过。两份 CSS 完整读取、32313 B/份、摘要 `bd60eaae7853b8e3b2f6ede8a9a7d46396329c4124a2bb546f4dddfa77cf6d76` 相同。

**独立持久化**：从真实 PostgreSQL（非之前 HTTP 响应推断）逐次读取六份 create/update/close 快照。直连三阶段各 2 行，网关三阶段各 3 行，全部逐字段精确匹配锁定期望；两个不同工单均关闭。失败后最终 SQL 仍为预期三行，逐字等于网关关闭快照，无额外工单。此为一次完整真实工作流的实证，不证明全部低权限、退出/越权、非法输入、附件、所有 HTTP 方法或浏览器功能已验证。

真实同一自有应用容器实际停止（running true→false/exited，stop 命令 575.852 ms）；后续 direct `GET /healthz` 没有完成，停后该 worker Docker 命令实耗 15010.297 ms，返回全局期限分类 `deadline_error/WorkerDeadline`（未保存 worker 内部实际耗时），**既非明确 connect timeout 也不是恢复时间**。因此未进入重启/日志关联。预期的 V9 38 个非静态应用请求 RID、20 个网关业务请求 RID（含工单写入）仍缺实际日志关联，原日志未保存，不从请求收据或 V10 重建；V9 核心业务子集证据可成立但其整轮 gate 不通过。

## 4. V10：真实停机恢复与新请求日志专项通过

单独预锁的新项目，保持同源/配置/应用及数据库版本，重新 seed 一条测试工单，**不重复 V9 工单业务写入**。真实运行 140.30 s（全轮外层耗时，非恢复耗时），runner RC0、441/441 Docker 命令 RC0。两入口停止前后四个独立认证只读组各 8 完整 HTTP（7 GET 200、1 登录 POST 302），合计 32；另有 readiness 与故障请求。实际 40 完整 HTTP = 34 GET 200、4 登录 POST 302、1 停机 GET 503、1 恢复 readiness GET 502。40 次普通 transport 完整，另有专用直连失败探测，不把预期 503/502 或连接失败算业务成功。

| 过程 | 实际断言 |
| --- | --- |
| 停机前 | 直连/代理登录、API 已知工单、实际表单字段、CSS 及 SQL 只读核对均通过；确认原应用容器身份与运行态。 |
| 实际 stop | 同一应用容器 running→exited；命令 354.101 ms。 |
| 停机直连 | 专用 `/healthz` 探测真实在 connect 阶段 `TimeoutError`，5004.947 ms（约 5.005 s），worker 有效预算约 14.682 s，独立记录 route 已核、未发出 HTTP 请求、未建立已验证 peer；非 V9 的全局 deadline。 |
| 停机代理 | 一次完整 HTTP 503，正文精确 `no healthy upstream\n`（20 B），网关同 RID 记录 `no_healthy_upstream`、空 upstream，应用无相应 Started/Completed；没有重试为成功。 |
| 实际 start | 原**同一容器 ID** 重启至 running，命令 366.008 ms；复核应用/数据库/网关/worker 制品、版本、网络及线路，应用健康别名重新可用。恢复 readiness 实际 502 后 200，保留失败而非声称零中断。 |
| 恢复业务 | 两入口重新登录、API 读取同一 seed、表单字段和静态 CSS 均通过；四份 CSS 各 32313 B，与 V9 同摘要。 |

四组只读各有独立 SQL 快照，加 seed 和最终核验共六份；始末均只有同一 seed 一行、逐字相等。实际工单业务写入为 0（未重放创建/修改/关闭，但已做认证读取；四次 login POST 是登录）。seed 初始化与登录属于准备及认证，不是工单业务写入。

**新 RID 关联**：停止前、重启后各 16 个业务 HTTP 事件的预锁关联合格（每段 14 个非静态应用日志关联、8 个网关日志关联；同一代理请求可同时出现两种证据），另有停机 503 的一条独立网关关联；共 33 个新事件通过关联，合计应用非静态 28、网关 17（含故障），这些数不相加当作独立请求总数。实际唯一 RID 集合通过检查。只保留脱敏关联收据，不公开原始日志。**这不补足 V9 历史 38 应用、20 网关 RID 的缺口。**

单次 stop/连接超时/503/重启及随后双入口正确读取为真实恢复路径证据，非 [A3.3 的固定 1 Hz、5 秒绝对期限、稳定恢复窗口/连续失败槽](../acceptance-plan.md) 或双实例零失败/业务写响应丢失/滚动发布及回退测量，不报 A3.3 恢复 SLA。

## 5. 安全退出与待验范围

两轮独立归档清单实际重哈希通过，外层清理后验各 13/13，原有容器/网络/卷集合和原运行状态一致，自有 runtime/PID 已退出；不停止或修改其他应用。V9 整体失败与 V10 专项通过均保留门槛和未验字段，未裁掉不利请求，不重试 V9 写入或补造原始日志。

核心单实例自动化业务路径与新故障恢复专项有效，但宿主回环/隧道、真实浏览器或官方客户端、V9 历史日志关联、两类权限与全部业务功能、双实例共享状态/切换仍未全量验证。A3.1 整体未通过，后续按 [现行 A3](../acceptance-plan.md) 补足范围；A3.2 全场景、A3.3 运行期故障和回退、A3.4 长稳和监控、A3.5 可选 Nginx 对照、A4 发布均不由本结果替代。

## 6. 私有归档追溯

维护者保管以下逻辑名及相对文件；完整输入与相应真实执行归档分别校验。只提交脱敏版本、合成测试统计、指纹及验证边界，不提交私有绝对路径、真实配置/容器身份、Cookie、密钥、账号、工单内容、原始 HTTP/日志。

| 证据 | SHA-256 | 范围 |
| --- | --- | --- |
| V9-STAGE / SHA256SUMS | `062f77f9805079b3a1ab01fe602be3a31949f933d3cc5da8ef32a6fae8cf8489` | 12/12 冻结输入 |
| V9-STAGE / 离线冻结包 | `1bda12f6fd3cbc2b19151fbdc5f27b0e0478c0cc5edf5d65d59848e23d346e6a` | 版本、入口及配置 |
| V9 / evidence.tar.gz | `e5da6a242248997490edccefef9c26fcbc3e4b56a66d02ecedd854e9f3af893c` | 40/40；真实核心业务、失败探测、后验清理 |
| V9 / SHA256SUMS | `84afd26d2a825fd5e4bfbb296706dfc459bc800421ea9c57900ce9e39fdaf3a1` | 归档逐项清单 |
| V9 / FINAL-RESULT.json | `2e9e91521016d4288a317d1a00ad1c23a7f623075c221df662e9746e8b810dc7` | 核心业务子集、整体未过 |
| V9 / post-cleanup-verification.json | `7c28cac8d207f70af4a0eba2e5e73a72ad18f668c713e4adc5027e526b23f8e4` | 13/13 后验 |
| V10-STAGE / SHA256SUMS | `ba4e4dcfc8e85c8d9f63918a09eca9df62114ca140ea0a1820847385b64cbdf2` | 12/12 冻结输入 |
| V10-STAGE / 离线冻结包 | `29e194611bc87a93c1da44993e1d277132204feac2d9e8953ea0c6d937fdf0c5` | 恢复/新日志专项入口 |
| V10 / evidence.tar.gz | `77a41b750bbed723bbb2bcd9fa3a4d72e02a1dd2c2624f4b3c26b97b43627a42` | 55/55；恢复、新读取与日志、清理 |
| V10 / SHA256SUMS | `5674e92b855e0a82fa88df3fc48aaaf0d1ae7ebd71401e7d049159906d4e8d69` | 归档逐项清单 |
| V10 / FINAL-RESULT.json | `c353f4b60a7a3b33ff371f2acbbea229392cae15e21b54dc7eed4597bd2de588` | 恢复及新日志专项过，A3.1 整体未过 |
| V10 / post-cleanup-verification.json | `3db79ec045de9102438d72e32a615fb33872c9780c1e52b5326b36d2bdf59a79` | 13/13 后验 |

相对 `result/http-events.json` 与 `transport-receipts.json` 保留两轮 HTTP/传输断言；`seed-diagnostics.json`、`issue-form-field-checks.json`、`sql-*.json`、`asset-*.json` 记录独立验证；V9 `owned-app-stopped-state.json` 与 V10 `stopped-probe.json`、`stopped-proxy-http.json`、`correlation-*.json`、`restart-artifacts.json`、`recovery-supplement-gates.json` 分列真实故障和恢复。各 `runner-start.json`、`runner-exit.json`、`result/outcome.json` 和后验核验区分有效子集/整体结果。V9 原历史日志缺失是实质证据缺口，V10 不可替代。复验须另获维护者批准，在各自已校验冻结 stage 的计划、实际入口、版本及隔离配置下执行，不在普通文档检查时运行真实业务。
