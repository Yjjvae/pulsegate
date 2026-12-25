# 可选单机监控

在 [D3 演示](../compose/README.md)健康后，从当前目录执行以下命令。主机需有 Docker Compose v2、Python 3 和空闲的回环端口 3300。默认连接 pulsegate-ecs_default，切换项目时用 GATEWAY_NETWORK 指定有 gateway 服务的网络。网关应绑定宿主回环 8080，启用默认 /api/hello 双上游演示。此指南维护当前可选演示监控操作；历史演练证据见[远端记录](../../docs/pulsegate-remote-plan.md#d4)，原始结果和抓取时窗按[交接证据规范](../../docs/pulsegate-remote-plan.md#remote-evidence)独立归档。

先核对 `docker compose config` 的最终网络与端口：Grafana 只应发布到宿主回环 `127.0.0.1:3300`，Prometheus 不应发布宿主机端口。确认接入的是本次演示网络，避免与其他业务流量和版本混用。

```bash
docker compose up -d
docker compose port grafana 3000
python3 verify.py
```

通过 SSH 转发 `-L 127.0.0.1:13300:127.0.0.1:3300`，打开 http://127.0.0.1:13300/d/pulsegate/ 。Grafana 只提供匿名只读访问，限可信单机演示；不得把此匿名界面改为公网或全接口绑定，也不要将默认回环 SSH 转发改为对外监听。Prometheus 没有宿主机端口，每 5 秒抓取一次，保留上限为 6 小时或 256 MB。验证脚本会主动访问模拟接口，再通过 Grafana 数据源执行六个面板查询，最多等待约 90 秒。无业务流量时 P99 可能没有有效值。

部署 CI 使用 `validate_dashboard.py --rules` 从六个面板的全部目标生成规则，交由编排指定 Prometheus 镜像内 `promtool` 校验配置及 PromQL 语法；默认 demo 的实际 `/metrics` 采样随后通过 `validate_dashboard.py --metrics` 核对各查询引用的网关指标名。`up` 是 Prometheus 自身生成的抓取状态，单独校验当前 `pulsegate` 抓取任务选择器。这是配置/查询语法及指标名称契约检查，不代表实际 Grafana 数据源查询已通过；仍须在健康的隔离演示环境按上述 `verify.py` 执行六面板查询。

[指标说明](../../docs/metrics.md)区分代理调用、上游尝试与 HTTP 状态。后者包含健康检查和抓取流量。P99 是一分钟直方图估算，超过最高有限桶 1 秒时须结合日志或客户端耗时，不能据此判断真实最大延迟。Redis 双网关使用独立网络，不纳入本面板。

监控按需安装，启动后随 Docker 恢复，手动停止后保持停止。需要清理可丢弃的本次监控环境时，先确认 Compose 项目和网络归属并保存所需脱敏证据。只有确认不再需要本次监控数据，才在本指南对应目录运行 `docker compose down -v` 删除监控项目的数据卷和网络连接；先清理监控，再拆除网关网络。重建同名网关但更换指标口径时不要混合前后样本。
