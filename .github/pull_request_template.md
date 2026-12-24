## Why

<!-- 这项变更解决什么问题？ -->

## What changed

<!-- 做了什么？ -->

## Out of scope

<!-- 明确没有做什么？ -->

## Verification

<!-- 按实际变更路径选择 docs/development.md 的 CI 分流和检查规则（deploy/ 下仅两份明确列入白名单的 README 可进入轻量范围，其他路径仍走常规检查）。只记录实际执行的命令与结果，不将示例命令、历史测试或未运行的 CI 当成本次通过。 -->

- 检查范围与依据：
- 已执行的命令、测试发现/通过数及结果：
- 未执行、跳过或证据不足的检查及原因：

<!--
常规源码变更的基本本地检查示例：
cmake --preset debug
cmake --build --preset debug --parallel 4
ctest --preset debug --output-on-failure --no-tests=error
纯文档按实际路径检查差异、链接、事实和命令；仅轻量 CI 适用时不冒充构建已验证。
正式发布按 docs/acceptance-plan.md A4 另核对最终 SHA 的完整质量门禁，包括手动/定时 TSan 证据。
-->

## Impact and risk

<!-- 兼容性、性能、安全影响，以及回滚方式。 -->
