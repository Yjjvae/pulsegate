# Contributing to PulseGate

## 开发流程

1. 从最新 `main` 创建短生命周期分支；
2. 在本地完成实现、测试和文档；
3. 检查差异中没有密钥、构建产物和无关修改；
4. 使用语义化提交信息；
5. 推送分支并创建 Pull Request；
6. 等待构建与测试检查通过后再合并。

```bash
git switch main
git pull --ff-only
git switch -c fix/proxy-timeout

cmake --preset debug
cmake --build --preset debug
ctest --preset debug

git status --short
git diff
git add src/http/reverse_proxy.cpp tests/unit/reverse_proxy_test.cpp
git commit -m "fix(proxy): enforce the upstream response deadline"
git push -u origin HEAD
```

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

有对应计划时，在 PR 描述的动机部分注明计划编号，例如「关联部署计划 D3，支持单机发布失败后自动恢复上一版本」。GitHub 自动分配的 PR 编号与计划编号分开记录。

PR 描述应包含以下内容。

- 变更动机；
- 已完成和明确未完成的内容；
- 可复现的测试命令；
- 兼容性或性能影响；
- 风险和回滚方式。

禁止向仓库提交 Token、SSH 私钥、密码、`.env` 或真实生产配置。
