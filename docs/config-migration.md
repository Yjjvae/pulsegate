# 配置与构建迁移

从 v1.0.0 升级到主线时，先迁移启动命令与 YAML，再核对[代理指标](metrics.md)和[共享限流选项](gateway.md#共享路由限流)。旧版二进制和配置应一同保留，回退时成对恢复。

## 从 v2.0.0 升级到 v2.1.0

- 原有明文 YAML 无需启用 TLS；`max_idle_connections_per_endpoint` 可省略，默认仍为 min(8, 总容量)。SIGHUP 仅允许日志及两项池容量的兼容更新，其余设置需要重启。
- 启用 TLS 需新增 `server.tls`、安全挂载可由运行用户读取的证书链和私钥，并将直接探针改为 HTTPS。一个监听器只接受一种传输方式；上游仍为 HTTP，证书轮换需要重启或滚动替换。见[HTTPS 部署示例](https.md#container-deployment)。
- 请求分块定界及流式代理上传按[网关运行边界](gateway.md#代理与响应边界)处理。若直接依赖传输分块形式的测试或上游实现，应核对实际 HTTP 内容与合法定界；流式上传发生后截断不保证上游尚未产生副作用。
- 容器升级先确认实际 source SHA、目标为 `runtime` 而非最后的 mock stage、镜像摘要与当前配置。启用共享路由配额须构建 `PULSEGATE_ENABLE_REDIS=ON`；仅编译 ON 不会使未配置 Redis 的路由自动共享限流。
- 回退需保留上一套实际已验证的镜像、配置、探针及兼容秘密材料；v2.0.0 源码标签并不等于有可回退镜像。旧 HTTP 版本不能以原 HTTPS 套接字与客户端协议无损回退。Redis 共享配额的回退另须保持桶与状态兼容。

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
| `--proxy-cache-ttl-ms`、`--proxy-cache-max-bytes`、`--proxy-cache-entry-max-bytes`、`--proxy-cache-shards` | 移除这些参数和整个 `routes[].cache` 块，网关不再提供响应缓存 |
| `--document-root` | 主程序不再注册静态文件路由。需独立提供静态服务。静态组件及单测已迁入 examples |

删除 `server.output_high_water_bytes`、`server.output_low_water_bytes` 和 `upstreams[].pool_shards`。这三个旧字段没有接入运行路径，没有等价替代项。每个上游端点有自己的池，总容量用 `max_connections_per_endpoint` 设置，空闲容量用 `max_idle_connections_per_endpoint` 设置（缺省为 min(8, 总容量)，显式值在 1 到总容量之间）。请求头和正文的配置上限分别是 64 KiB 和 16 MiB，默认值分别是 16 KiB 和 1 MiB。上游地址使用主机名或 IP 和数字端口，IPv6 例如 `[::1]:9001`。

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

不改写请求路径及查询串。全局限流先于路由匹配，健康检查和未匹配请求也会消耗令牌。路由限流只作用于匹配的请求。两处省略限流块即关闭对应限制，配置时速率和突发容量必须为正的有限数。`per_client` 默认为 false，开启时按 TCP 对端 IP 分桶。SIGHUP 动态更新日志及两项端点池容量，修改限流或其他静态项需要重启，校验失败或静态项变化时整份候选不应用。

[本地示例](../config/pulsegate.example.yaml)保留 /api/ 和 /proxy/，两者均不缓存响应。[容器示例](../config/pulsegate.docker.yaml)继续使用 /api/ 与 Compose 服务名。演示网关将外部 DNS 回退指向容器自身，接入外部域名前移除 Compose 中 gateway 的 `dns` 覆盖并重新创建容器。旧命令行代理迁入 YAML 后，路由指标从 `reverse_proxy` 变为 `config:/proxy/`，按旧路由名筛选的查询需同步调整。

## PR 05 可选示例

默认构建只提供网关程序。使用[示例构建命令](development.md#同步服务器与静态文件示例)开启 `PULSEGATE_BUILD_EXAMPLES=ON` 后，同步程序从构建目录的 `app/` 移至 `examples/`。同步服务器和静态处理器分别由 `pulsegate_sync_server` 与 `pulsegate_static_files` 提供，链接相应目标即可沿用原来的头文件名。静态处理器是组件，开启示例也不会给网关添加静态路由。

原 `pulsegate_integration_tests` 中的同步用例和原单测中的静态用例合入 `pulsegate_example_tests`。同时开启测试和示例后可用 `ctest -L examples` 单独运行。关闭 `PULSEGATE_BUILD_TESTS` 时示例可独立构建，无需 GoogleTest。

## PR 06 移除响应缓存

这是破坏性变更。删除每条路由下的整个 `cache` 块，保留同级的 `rate_limit`、`path_prefix` 和 `upstream`。即使是 `cache: null` 或 `cache: {enabled: false}`，校验也会列出路径，例如 `routes[1].cache`。先用新二进制执行 `--check-config FILE`，再切换二进制和配置并重启。回退时恢复旧镜像与匹配的旧配置。

- 转发行为发生变化。同一 URL 的两次获准 GET 会分别访问上游，HEAD 也会访问上游且不向客户端写正文。原先命中率高的路由需要重新评估上游容量。连接池仍可复用 TCP 连接。
- 网关不再生成 HIT、MISS 或 BYPASS，也会过滤上游响应中的 `X-Cache`。上游的 `Cache-Control` 等标准缓存指令仍可传递给客户端。
- 移除 JSON 和文本访问日志的 `cache` 字段。保留 `upstream`、`status`、`outcome`。移除 `pulsegate_cache_requests_total` 和 `pulsegate_response_cache_operations_total`。上线前调整日志解析、命中率面板和告警，缺失的时间序列不能解释成零次命中。
- C++ 调用方移除 `Router::add` 的第三个参数和 `RouteConfig::cache`。删除了 ResponseCache、相关请求上下文字段与缓存指标接口。
