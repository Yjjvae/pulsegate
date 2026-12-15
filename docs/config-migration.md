# P2 配置与构建迁移

2026-12-14 · 本地开发版的破坏性变更。计划编号不代表已发布版本。旧版二进制和配置应一同保留，回退时成对恢复。

## 启动和检查

```bash
./build/debug/app/pulsegate --check-config config/pulsegate.example.yaml
./build/debug/app/pulsegate --config config/pulsegate.example.yaml
```

检查成功退出 0，失败退出 1，并在标准错误中列出问题和字段路径。也可使用 `--config FILE --check-config`。检查阶段只读本地文件，不启动 worker、不监听、不解析上游 DNS、不连接上游。端口占用、服务发现和上游健康仍要实际启动验证。保留 `--help`、`-h`、`--version`。无参数启动使用默认 Config，在 127.0.0.1:8080 提供本地路由，默认 1 个 I/O worker，无文件可重载。

## 旧参数对应关系

| 旧参数 | 迁移方式 |
|---|---|
| `--listen HOST:PORT` | `server.listen_host` 使用 IP 地址，`server.listen_port` 为 1 到 65535 |
| `--threads` | `server.io_threads`，需要固定并发时显式填写 |
| 多个 `--proxy-upstream` | 同一组 `upstreams[].endpoints`，用 `routes[].upstream` 引用组名并保留 `path_prefix: /proxy/` |
| `--rate-limit`、`--rate-burst`、`--rate-per-client` | `global_rate_limit` 下的 `requests_per_second`、`burst`、`per_client` |
| `--proxy-rate-limit`、`--proxy-rate-burst`、`--proxy-rate-per-client` | 对应路由 `rate_limit` 下的同名 YAML 字段 |
| `--proxy-cache-ttl-ms`、`--proxy-cache-max-bytes`、`--proxy-cache-entry-max-bytes`、`--proxy-cache-shards` | `routes[].cache.enabled: true` 并设置 `ttl_ms`、`max_bytes`、`max_object_bytes`、`shards`。单个对象必须能放进一个分片 |
| `--document-root` | 主程序不再注册静态文件路由。需独立提供静态服务。静态组件及单测已迁入 examples |

删除 `server.output_high_water_bytes`、`server.output_low_water_bytes` 和 `upstreams[].pool_shards`。这三个旧字段没有接入运行路径，没有等价替代项。每个上游端点有自己的池，容量用 `max_connections_per_endpoint` 设置。请求头和正文上限与解析器一致，分别是 64 KiB 和 16 MiB。上游地址使用主机名或 IP 和数字端口，IPv6 例如 `[::1]:9001`。

## 两个上游和两级限流

```yaml
server: {listen_host: 127.0.0.1, listen_port: 8080, io_threads: 4}
global_rate_limit: {requests_per_second: 100, burst: 200, per_client: true}
upstreams:
  - name: demo
    endpoints: ["127.0.0.1:9001", "127.0.0.1:9002"]
routes:
  - path_prefix: /proxy/
    upstream: demo
    rate_limit: {requests_per_second: 20, burst: 40, per_client: true}
```

不改写请求路径及查询串。全局限流先于路由匹配，健康检查和未匹配请求也会消耗令牌。路由限流只作用于匹配的请求。两处省略限流块即关闭对应限制，配置时速率和突发容量必须为正的有限数。`per_client` 默认为 false，开启时按 TCP 对端 IP 分桶。SIGHUP 只动态更新日志设置，修改限流或其他静态项需要重启，失败保留旧快照。

[本地示例](../config/pulsegate.example.yaml)保留带缓存的 /api/ 和无缓存的 /proxy/。[容器示例](../config/pulsegate.docker.yaml)继续使用 /api/ 与 Compose 服务名。演示网关将外部 DNS 回退指向容器自身，接入外部域名前移除 Compose 中 gateway 的 `dns` 覆盖并重新创建容器。旧命令行代理迁入 YAML 后，路由指标从 `reverse_proxy` 变为 `config:/proxy/`，按旧路由名筛选的查询需同步调整。缓存功能的删除属于 PR 06。

## PR 05 可选示例

默认构建只提供网关程序。使用[示例构建命令](development.md#阶段-1同步-http-基线验收)开启 `PULSEGATE_BUILD_EXAMPLES=ON` 后，同步程序从构建目录的 `app/` 移至 `examples/`。同步服务器和静态处理器分别由 `pulsegate_sync_server` 与 `pulsegate_static_files` 提供，链接相应目标即可沿用原来的头文件名。静态处理器是组件，开启示例也不会给网关添加静态路由。

原 `pulsegate_integration_tests` 中的同步用例和原单测中的静态用例合入 `pulsegate_example_tests`。同时开启测试和示例后可用 `ctest -L examples` 单独运行。关闭 `PULSEGATE_BUILD_TESTS` 时示例可独立构建，无需 GoogleTest。
