# Contributing to PulseGate

## 开发流程

1. 从最新远端 `main` 或明确的前置分支创建独立 worktree 和短生命周期分支，不改动原工作区；
2. 在独立工作区完成每个可复现阶段的实现、测试和文档；
3. 检查差异中没有密钥、构建产物、私密原始证据和无关修改；公开安全工具、合成测试数据及复现锁定清单可随阶段提交；
4. 每个可复现阶段验证后使用语义化提交信息单独提交，在获授权后推送；远端按记录的完整 commit SHA 检出并核对；
5. 按[开发约定](AGENTS.md)由维护者推送和创建 Pull Request；自动化助手按用户授权推进阶段与 PR；
6. 按实际改动适用的 [CI 分流与检查规则](docs/development.md#ci-如何选择检查)核对结果，适用验收通过并由维护者明确决定后才合入 `main`。正式发布需另外满足[发布验收计划](docs/acceptance-plan.md)的完整质量门禁。

```bash
git fetch origin main
git worktree add -b fix/proxy-timeout ../pulsegate-proxy-timeout origin/main
cd ../pulsegate-proxy-timeout

cmake --preset debug
cmake --build --preset debug
ctest --preset debug --output-on-failure --no-tests=error

git status --short
git diff
git add src/http/reverse_proxy.cpp tests/unit/reverse_proxy_test.cpp
git commit -m "fix(proxy): enforce the upstream response deadline"
git push -u origin HEAD
```

上例是源码修复的基本本地验证，不是完整发布验收。纯文档改动也需检查差异、链接、命令及事实依据，并运行适用的分类检查；不能因提交类型是 `docs` 或文件扩展名是 `.md` 就假定可跳过构建（例如 `deploy/` 下仅两份明确列入白名单的 README 可进入轻量范围，其他路径仍走常规检查；详见[开发指南的 CI 分流规则](docs/development.md#ci-如何选择检查)）。真实验证命令、结果及未运行原因需如实记录，不把文档审阅或轻量 CI 当成已重跑测试或正式发布门禁。

## 分支、提交和 PR 标题

统一使用语义化命名。类型按改动目的选择，常用 `feat`、`fix`、`refactor`、`perf`、`test`、`docs`、`build`、`ci` 和 `chore`。

| 对象 | 格式 | 示例 |
| --- | --- | --- |
| 分支 | `<type>/<short-topic>` | `feat/compose-rollback` |
| Commit 标题 | `<type>(<scope>): <summary>` | `feat(deploy): restore the previous release on startup failure` |
| PR 标题 | `<type>(<scope>): <summary>` | `feat(deploy): add automatic rollback for Compose releases` |

- 分支主题用小写英文，单词之间用连字符。类型直接作为分支前缀。
- Commit 和 PR 标题用英文，摘要以祈使动词开头。模块名 `scope` 可选，省略时同时去掉括号，例如 `docs: clarify the release process`。
- 每个 Commit 表达一个逻辑变化，PR 标题概括整体交付。Squash Merge 时沿用 PR 标题作为提交标题。
- PR 描述和可选的 Commit 正文用中文。计划编号只写在描述或正文中，不放入分支名、Commit 标题或 PR 标题。

## Pull Request

有对应计划时，在 PR 描述的动机部分注明计划编号，例如「关联部署计划 D3，支持单机发布失败后自动恢复上一版本」。GitHub 自动分配的 PR 编号与计划编号分开记录，实际 PR 链接按[开发交接](docs/development-status.md)维护；默认使用草稿 PR，依赖未合并时按开发约定选择正确的目标分支。

PR 描述应包含以下内容。

- 变更动机；
- 已完成和明确未完成的内容；
- 实际验证范围、可复现命令和结果（未运行、跳过及原因单列，CTest 实际发现数与通过数区分）；
- 兼容性或性能影响；
- 风险和回滚方式。

禁止向仓库提交 Token、SSH 私钥、密码、`.env` 或真实生产配置。
