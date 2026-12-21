# A0　v2.0 首轮验收基线

首轮候选锁定 [#55](https://github.com/Yjjvae/pulsegate/pull/55) 合入点 `b7c5102`，业务应用选 Redmine 6.1.7 与 PostgreSQL 18.7。已在本地验证单实例读取、停机后恢复和切回 P4 后的读取。本轮未启动 ECS，尚未确定发布标签。

## 版本和回退边界

| 用途 | 完整提交 | 核对结果 |
| --- | --- | --- |
| A1 正确性对照 [P1](p1-proxy-baseline.md) | `a6a13b436f4d6cafe6d187350e7b07eee0f25d12` | 本地历史分支保留了该提交，ECS 开机后核对旧检出并重建。若缺失，保留证据缺口，不用 P2 代替 |
| 流式代理 [P3](p3-proxy-baseline.md) | `105724220cdd9bf7bcf9ecb028fba99e6583a43b` | 早于 DNS 与故障转移修复，仅用于相应性能对照 |
| 非 Redis 业务回退候选 [P4](p4-proxy-baseline.md) | `fb9486e9f079afef05e0f59c0a3f8189d849728c` | 与候选实现有差异，同一业务配置可用。未引入 P5 共享配额，禁止用它回退依赖共享限流的路由 |
| 共享配额 [P5](p5-redis-quota.md) | `ecbf83ecd70c01eabc1f77aa64989b9938b38240` | 下列构建输入与候选相同，默认构建关闭 Redis。Redis 另建镜像、另测 |
| [D4](../pulsegate-remote-plan.md#d4) 演示回退 | `7208b23b95572db97b45d7e2d2abcd83c2a81974` | 与候选网关源码相同，验证部署文件、镜像和配置恢复 |
| A、T 初始对照 | `a04bf986c5a5fea6e23231adab28d9a2480dfd28` | 至本轮候选仅改文档 |
| 首轮候选及压测工具 | `b7c5102a864889a047ed6fd205378e381520f161` | A1 用该提交的工具测各版，显式指定相应的 `PULSEGATE_BIN`，另记被测源码 SHA |

```bash
git diff --exit-code ecbf83e b7c5102 -- CMakeLists.txt CMakePresets.json cmake \
  include src app config tools tests Dockerfile compose.yaml compose.redis.yaml
git diff --name-only a04bf98 b7c5102
```

[D3](../pulsegate-remote-plan.md#d3) 和 D4 的旧记录覆盖模拟上游故障、演示回退、单网关监控和独立双网关实验，未覆盖 Redmine。本地 D4 归档的四个文件和演示目录的六项校验均通过。已比对 `source.sha`、本地 Docker 镜像 ID 与 `images.ids`，运行旧包的 `bash check` 通过。演示 `gateway.yaml` SHA-256 为 `7273a54546e02e7feb1c75763b16defa032438d952a7253e823a32b87f8e422c`，与两个版本的 `config/pulsegate.docker.yaml` 一致。ECS 实际镜像和监控规则仍需上机核对。

## 本地接入预检

WSL2 x86_64、Ubuntu 26.04、GCC 15.2、Boost 1.90、CMake 4.2.3、Ninja。两个提交分别独立检出构建 Release，关闭测试和 Redis，使用本地缓存的依赖源码。两个程序的 `--version` 均为 `1.0.0`，用提交和摘要区分，A4 再统一版本。

| 制品 | SHA-256 |
| --- | --- |
| 候选程序 | `acb0c30b21769e9063f06698f5a9e07a9a4e860dfe0165ce80f07a1b92f28d84` |
| P4 程序 | `c4772dad8173bba776c879e80b034ab5ca6287b9b08e35a2c72b243eb07f2598` |
| [Redmine 官方镜像](https://hub.docker.com/_/redmine) `redmine:6.1.7` 仓库摘要 | `a5ba55df60dcc189e42bfc5ee47eaa03221c11d499cce4b8600c030dbb7cb8f1` |
| `postgres:18` 仓库摘要 | `64c8b0d31e4ab6ea665e8426ea406a94bf52de3c05b3a4a8bf713704eefa9328` |

1. 在隔离的 Docker 网络启动 PostgreSQL 和 Redmine，等待迁移完成。网关运行在宿主机，仅监听回环地址，2 个 I/O 线程，`path_prefix: /` 指向 Redmine 容器的桥接地址和 3000 端口。两个版本的 `--check-config` 均通过演示和业务配置。
2. 直连应用，用端点主机名或 IP（不带端口）作为 [Host](../../src/http/health_checker.cpp)。原镜像的 `GET /up`、`/login`、`/issues.json` 均为 200，`/healthz` 为 404。应用日志出现连续三次失败探测后，候选代理登录页和列表均返回 503，日志为 `no_healthy_upstream`。网关本地 `/healthz` 仍返回 200。
3. 仅在实验应用的 `plugins/pulsegate_probe/config/routes.rb` 加入下面一行，重启应用。该路由复用 Redmine 的 Rails 健康检查，应用停止时不可达。它不查询数据库，需另读已知工单。

   ```ruby
   get 'healthz', to: 'rails/health#show'
   ```

4. 用应用日志确认收到至少三次探测。两版均能经代理读取登录页和工单列表，返回 200。校验登录表单包含 `authenticity_token`，列表 JSON 与直连一致。
5. 在新测试库加载默认数据，通过 Rails 在公开测试项目中创建一条中文工单，用 SQL 核对编号、项目、标题和描述。通过[工单接口](https://www.redmine.org/projects/redmine/wiki/Rest_Issues)直连读取相同字段，再按下表顺序启动网关，逐次校验 `GET /issues/1.json`。复测时替换为实际工单编号。

| 操作 | 观察 |
| --- | --- |
| P4 → 候选 | 两版各 10/10 次返回完整 200，四个字段与预期一致 |
| 候选运行时停止唯一应用，保留数据库 | 应用探测地址不可达。工单请求出现 1 次 502（`truncated`），随后 503（`no_healthy_upstream`），网关自身探针仍为 200 |
| 重启应用，等待直连探针恢复后轮询业务 | 从停机到恢复期间共观察到 15 次 503。最终代理返回 200，原工单字段一致 |
| 手动切回 P4 | 10/10 次读取通过，数据库仍为一条预置工单 |

停机实验分阶段轮询，未连续采样，不能由错误次数推算中断时长。以上只覆盖匿名读和进程切换。登录提交、权限、写入、附件、双实例和自动回退仍待 A3 验证。A3 需检查网关重建 Host 后的重定向和表单来源，并避开本地路由。原始日志和校验清单保存在本地 `benchmarks/results/a0-b7c5102-GFeg8E/`，临时容器、网络与数据卷已清理。

## 首轮验收条件

下表为首轮建议值，维护者可在实测前调整。具体用例见[验收规划](../acceptance-plan.md)。稳定性与性能测试分开运行。

| 场景 | 负载与判据 |
| --- | --- |
| A1、A2 性能 | 4 worker、100 并发，预热 5 秒、采样 15 秒、每组 3 轮。同机交替、按中位数比较。超过同版波动且成功吞吐下降至少 5% 或完整响应 P99 上升至少 10% 时复测。历史约 2,000 RPS 仅供参考 |
| A3 正常业务 | 每秒独立发起 1 次已知工单读取，另做受控写入。长稳目标 110 分钟。非预期失败、正文错误、越权和重复写入均为零 |
| A3 双实例停一台 | 先确认两个实例共享业务状态并均有接流。持续读，目标零失败，单次读取期限 5 秒。重启后从实例直连探测恢复起，目标 10 秒内重新接流，核对实例日志 |
| A3 单机发布 | 正常切换目标 30 秒内完成，坏发布至旧版复验目标 60 秒内完成。另报业务中断，暂按 30 秒和 60 秒分别限制连续不可用时长。从首个失败请求发出，计至后续连续 10 次正确读取中第一次成功完成，保留各次起止时间和超时。演示恢复与真实业务恢复分别判定 |

ECS 采用北京 4 vCPU、8 GiB 独占时段。A1/A2 暂估 3–6 小时，A3 暂估 3–5 小时。开机前核对剩余抵扣和小时上限，额度不足先做正确性、业务读写、单上游故障与回退，延期项标明证据不足。候选、工具或配置变化后记录差异，重跑受影响的场景。
