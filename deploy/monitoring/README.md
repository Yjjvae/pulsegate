# 可选单机监控

在 [D3 演示](../compose/README.md)健康后，从当前目录执行以下命令。主机需有 Docker Compose v2、Python 3 和空闲的回环端口 3300。默认连接 pulsegate-ecs_default，切换项目时用 GATEWAY_NETWORK 指定有 gateway 服务的网络。网关应绑定宿主回环 8080，启用默认 /api/hello 双上游演示。

```bash
docker compose up -d
python3 verify.py
```

通过 SSH 转发 `-L 127.0.0.1:13300:127.0.0.1:3300`，打开 http://127.0.0.1:13300/d/pulsegate/ 。Grafana 只提供匿名只读访问，限可信单机演示。Prometheus 没有宿主机端口，每 5 秒抓取一次，保留上限为 6 小时或 256 MB。验证脚本会主动访问模拟接口，再通过 Grafana 数据源执行六个面板查询，最多等待约 90 秒。无业务流量时 P99 可能没有有效值。

[指标说明](../../docs/metrics.md)区分代理调用、上游尝试与 HTTP 状态。后者包含健康检查和抓取流量。P99 是一分钟直方图估算，超过最高有限桶 1 秒时须结合日志或客户端耗时，不能据此判断真实最大延迟。Redis 双网关使用独立网络，不纳入本面板。

监控按需安装，启动后随 Docker 恢复，手动停止后保持停止。先在当前目录运行 `docker compose down -v` 释放本次监控数据和网络连接，再拆除网关网络。重建同名网关但更换指标口径时不要混合前后样本。
