# PulseGate

PulseGate 是基于 C++20 和 Boost.Asio 的 HTTP/1.1 反向代理网关。它按路径前缀转发请求，使用轮询、健康检查和熔断选择上游，通过连接池复用 TCP 连接。合法定长响应保留 Content-Length，其他正文增量转发；慢客户端写完当前帧后网关才继续读取上游。

默认可以单实例运行。多实例需要共享路由额度时，可选用 Redis + Lua。默认入口为明文 HTTP，可显式启用[下游 HTTPS 终止](docs/https.md)，上游仍为 HTTP。支持 HTTP/1.1 分块请求体和有界流式代理上传。网关不缓存响应，暂不支持 WebSocket Upgrade、HTTP/2 或上游 HTTPS。

**版本说明**　本页对应 `main`，构建版本字符串为 `2.1.0`；正式版本以通过发布清单的[发布标签](https://github.com/Yjjvae/pulsegate/releases)为准。相较 v1.0.0，主线已移除旧启动参数、静态文件路由和响应缓存。升级前请查看[变更记录](CHANGELOG.md)和[迁移说明](docs/config-migration.md)。

## 用 Docker 跑通一次代理请求

在仓库根目录使用 Docker Engine 和 Compose v2，确保宿主机的 8080 端口空闲。默认 [Compose](compose.yaml) 会构建网关与两个 Python HTTP 上游，向宿主机发布 8080 端口。请在受控的开发环境中运行。

```bash
docker compose config -q
docker compose up --build -d --wait
curl --noproxy '*' --fail --retry 5 --retry-connrefused http://127.0.0.1:8080/livez
curl --noproxy '*' --include http://127.0.0.1:8080/api/hello
docker compose logs --tail=10 gateway
```

第一条请求由网关直接返回 `alive`。第二条请求经过代理，预期得到 HTTP 200 和正文 `hello from mock upstream`。多次请求可从访问日志的 `upstream` 字段核对实际选中的端点。只测存活接口无法验证代理链路。

结束演示时运行 `docker compose down`。配置挂载、DNS 与端口排错见 [Docker 指南](docs/docker-quickstart.md)；需要 HTTPS 时使用[独立的 TLS 配置变体](docs/https.md#container-deployment)。

## 从源码构建

需要 Linux、支持 C++20 的编译器、CMake 3.24+、Boost 1.83+、Git 和 Python 3。首次配置会获取固定版本的依赖。Ubuntu 24.04 安装命令、可选示例和诊断工具见[开发指南](docs/development.md)。

```bash
cmake --preset debug
cmake --build --preset debug --parallel 4
ctest --preset debug --output-on-failure --no-tests=error
./build/debug/app/pulsegate --check-config config/pulsegate.example.yaml
./build/debug/app/pulsegate --config config/pulsegate.example.yaml
```

配置检查只验证本地文件。要让上面的网关转发请求，按[本地联调步骤](docs/development.md#本地联调)启动两个上游。如果只需测试本地接口，可直接运行 `./build/debug/app/pulsegate`，默认监听 `127.0.0.1:8080`。

## 接口和配置

| 请求 | 用途 |
| --- | --- |
| `GET /healthz`、`GET /livez` | 本地健康与存活检查，分别返回 `ok` 和 `alive` |
| `GET /readyz` | 网关就绪状态，进入排空时返回 503 |
| `GET /metrics` | Prometheus 文本指标，包含连接池、代理、限流和日志丢弃计数 |
| `GET /api/version` | 当前程序的版本字符串 |
| `POST /echo` | 回显请求正文 |
| `/api/…`、`/proxy/…` | 由 YAML 配置的代理前缀，保留请求路径和查询串 |

| 场景 | 配置 | 上游 |
| --- | --- | --- |
| 本地联调 | [pulsegate.example.yaml](config/pulsegate.example.yaml) | 127.0.0.1 的 9001、9002 端口，配置 `/proxy/` 和 `/api/` |
| 默认 Compose | [pulsegate.docker.yaml](config/pulsegate.docker.yaml) | `upstream-a:9000` 和 `upstream-b:9000`，配置 `/api/` |
| 双网关共享配额 | [pulsegate.redis.yaml](config/pulsegate.redis.yaml) | 一个业务上游和一个 Redis，分别验证 `/plain/`、`/strict/` 和 `/local/` |

`SIGHUP` 热更新日志设置与每端点连接池的总连接、空闲连接上限。监听地址、TLS 证书及握手配置、路由、上游其他设置和限流配置修改后需要重启。收到 `SIGINT` 或 `SIGTERM` 后，网关停止接受新连接，等待在途请求完成，超过宽限期则取消剩余会话。

## 进一步阅读

- [运行行为](docs/gateway.md)涵盖请求路径、连接复用、超时、故障转移和共享限流。
- [指标说明](docs/metrics.md)区分排队、建连与代理总耗时。[故障复盘](docs/incident-reviews.md)记录复现条件、根因和修复依据。
- [压测方法](benchmarks/README.md)区分本地健康检查和实际代理流量。[实验报告索引](docs/README.md#实验报告)按验证目标组织结果。
- [Kubernetes 双副本部署示例](deploy/kubernetes/README.md)（含可选 HTTPS）；[双节点容量](docs/benchmarks/p72-kubernetes-capacity.md)及[共享配额](docs/benchmarks/p73-kubernetes-redis-quota.md)为历史限定实测，不代表本次制品的生产集群验收。
- [贡献约定](CONTRIBUTING.md)说明分支、提交和 PR 规范。[文档索引](docs/README.md)汇总开发、部署、规划与历史记录。
