# PulseGate 开发约定

PulseGate 是 C++20 / Boost.Asio HTTP 反向代理网关。开发目标是让连接生命周期、异常处理和性能结论都能用测试或实验解释。

## 接手工作

- 先用 `git rev-parse --show-toplevel` 和 `git status -sb` 核对当前检出。命令从含 `CMakeLists.txt`、`app/`、`src/` 的仓库根执行。旧目录 `http_server` 不再是开发入口，源码里的同名文件仍有效。
- 先读 [开发交接](docs/development-status.md) 与[现行 A/T 验收计划](docs/acceptance-plan.md)确认当前进度、分工及验收条件。[历史重构计划](docs/refactoring-plan.md)仅用于 P0–P5 设计与验收追溯，未实施的 P6/P7 只在现行验收计划维护。跨环境工作按[远端目录布局](docs/pulsegate-remote-plan.md#remote-layout)、[交接与归档字段](docs/pulsegate-remote-plan.md#remote-evidence)，具体发布与监控操作见[单机发布手册](deploy/compose/README.md)、[监控指南](deploy/monitoring/README.md)。[文档索引](docs/README.md)区分现行入口和历史资料，当前实现以代码和实测为准。
- 保留已有修改和未跟踪的工具、文档。遵循 [贡献约定](CONTRIBUTING.md)，按任务显式选择文件，区分计划中的 PR 编号、实际提交和已发布版本。完成阶段后同步交接状态与验证证据。
- 每个任务使用独立 worktree 和分支，以最新远端 `main` 或明确的前置分支为起点，不改动用户原工作区。每个可独立复现的阶段验证后单独提交，并在获得推送授权后同步该阶段；远端按记录的完整 commit SHA 检出并核对，不依赖可移动的分支名。遵循 [语义化命名规范](CONTRIBUTING.md#分支提交和-pr-标题)，分支使用 `<type>/<short-topic>`，主题用小写英文和连字符。Commit 与 PR 标题使用英文 `<type>(<scope>): <summary>`，模块名可省略，摘要用祈使句。PR 描述和可选的 Commit 正文使用中文。计划编号只放在描述或正文中。
- 默认由维护者推送。自动化助手按用户授权执行阶段推送、创建 PR 和检查 CI；合入 `main` 须通过适用验收并由维护者明确决定，未满足推进门槛的实验不得合入产品。创建 PR 时默认使用草稿，在描述中注明关联计划，并在交接文档记录实际链接。若依赖尚未合并，先以直接前置分支为目标，前置合并后核对目标分支和差异。
- 可公开的安全测试工具、合成测试数据和复现锁定清单可以随阶段提交；私密配置、真实业务数据、凭证和原始实测证据独立受限保存，不提交到 Git。个人准备材料只保存在本地 `docs/private/` 或已忽略的笔记文件中，不加入 Git 或 PR 描述。公开故障复盘只记录现象、复现步骤、根因、修复取舍与验证证据。提交前检查暂存内容，禁止强制添加本地笔记。

## 多代理阶段收尾门禁

- 分工前记录 base commit、分支、worktree 和负责代理；每个 worktree 同时只允许一个写入者。并行审阅和准备可以复用只读快照，同一共享测试资源上的实机性能实验必须串行，避免相互干扰。
- 每个代理在实验、阶段或任务结束（包括中断）交接前，必须明确状态：`ACCEPTED`（验收通过）、`REJECTED`（候选不接受）、`LIMITED`（结论有限）、`BLOCKED`（尚有阻塞）。交接至少写明实际工作树 status 及剩余项处置、完整 checkpoint commit SHA、tree SHA、实际验证范围与未验证项、证据的脱敏逻辑位置及下一步；已授权且符合推送条件的阶段记录远端分支及实际核对的完整 SHA，未推送说明原因。无提交的废弃试验注明基线和处理原因。区分源码审阅、实测、CI 和正式验收，不用未验证检查点冒充通过。
- 有价值的源码、测试与可公开文档必须有可恢复的本地 checkpoint commit，不因等待评审、未合入 main 或中途停止而长期留在工作区。可公开、完成适用安全和来源检查且值得续作的改动，在获授权后尽早普通推送独立分支，核对远端 ref 的完整 SHA；推送不要求最终业务或性能验收完成，未验证或未通过的状态如实交接，不得直接合入 main。未闭环但值得归档的实验源码可保存本地归档 checkpoint，注明历史状态、限制和不得直接合入，不把明确拒绝的候选、无效实验结果或私密材料推送远端。
- 收尾前逐项核对 `git status --short --untracked-files=all --ignored=matching`、`git diff` 和 `git diff --cached`，对未跟踪及 ignored 文件确认用途与保留位置。只逐文件暂存已审阅范围，不使用 `git add -A` 或 `git add -f`。私密、原始证据与本地笔记留在受限的忽略目录，绝不进入 checkpoint 或远端。无价值的失败改动明确标记废弃；确认没有独有数据、引用或证据且获授权后才能清除。
- 协调者明确不同代理担任作者与独立审阅者，无法独审则记录阻塞、不冒充已复审。审阅者核对 checkpoint 的精确差异、验证与隐私边界，小改动也做快速复审。产品候选执行[实际影响范围适用的测试与 CI](docs/development.md#ci-如何选择检查)，组合修改补相关交互验证，不重复已充分验证且不受影响的实验。main 合入与正式发布仍由维护者决定，checkpoint 和归档不等于验收。
- 完成的判据是：工作区无未处置改动，阶段状态、checkpoint 和证据都能定位，已授权推送的成果能从远端恢复。结束时只有获授权并确认 worktree 未锁定、无人使用、无未提交或独有未跟踪/ignored 数据且提交引用可恢复，才用普通 `git worktree remove`；不强制移除、不删除有效引用。不能安全移除的目录按授权可逆归档并记录恢复索引，不得静默遗留。CI 无法检查本地工作区，这个门禁由负责代理在交接时实际核对。

## 实现边界

- CMake 目标与依赖分别见各目录的 CMakeLists 和 [依赖说明](docs/dependencies.md)。头文件放在 `include/pulsegate/` 对应模块。遵循 `.clang-format` 和已有命名。仅格式化本次改动。
- `src/runtime/` 管理 worker，`src/net/` 管理网络基础对象，代理事务和协议位于 `src/http/`。I/O worker 上避免阻塞。Session 与上游池各有自己的 strand，池状态在池 strand 修改，完成回调投递至调用方 executor。
- 异步操作跨挂起点保留必要的所有权。租约只能归还或丢弃一次，取消、超时和停机竞争时等待者只完成一次。上游响应边界不确定时丢弃连接。已向下游发头后，失败时关闭流并记录原因，不能再写第二份错误响应。
- 对故障先补稳定复现，再做最小修复。区分 HTTP 状态、传输是否完整与失败责任。优先用事件同步控制测试时序，避免用固定延时证明排队或并发顺序。
- 本地核心重构维护默认构建、配置、CI 和压测工具。远程验证使用同版本独立检出和单独结果目录，不复制 build；远端目录及证据规范见[部署约定](docs/pulsegate-remote-plan.md#remote-layout)、[交接证据](docs/pulsegate-remote-plan.md#remote-evidence)，实际部署/监控看对应手册、发布节奏看[验收计划](docs/acceptance-plan.md)。仓库不存放凭证和真实环境配置。

## 构建与验收

```bash
cmake --preset debug
cmake --build --preset debug --parallel 4
ctest --preset debug --output-on-failure --no-tests=error
```

Linux 回环套接字用于集成测试。若环境受限，分别记录环境问题和断言失败。修改异步生命周期时另用 `asan`（含 UBSan）与 `tsan` 两套预设分别配置、构建、测试。跨路径迁移后检查缓存里的 `CMAKE_HOME_DIRECTORY`，失效的构建目录单独重建。

[压测说明](benchmarks/README.md) 和 [P0 报告](docs/benchmarks/p0-proxy-baseline.md) 定义实验口径。复测显式指定 `PULSEGATE_BIN`，使用新结果目录，保留 P0 原始数据。分别报告成功吞吐、错误、正文完整性与延迟，区分本地健康检查和真实代理路径。
