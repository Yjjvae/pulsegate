# 代理指标与监控迁移

仍从网关现有的 `GET /metrics` 抓取 Prometheus 0.0.4 文本。每个 Observability 实例使用独立的 prometheus-cpp 注册表。没有新端口、独立采集线程或 Pushgateway。指标在本进程内累计，重启会清零。

## 同一个请求，按不同事件计数

以下指标名均带 `pulsegate_` 前缀。耗时使用单调时钟，单位为秒。直方图的累计桶上界为 0.001、0.005、0.025、0.1、1 和 +Inf，恰好等于上界的观测落在该桶内。没有观测到某个标签组合时，相应序列可能尚未创建。

| 指标 | 旧口径 | 当前口径 |
| --- | --- | --- |
| `upstream_pool_waiters` | 存在 gauge，实际排队没有更新它 | 所有池当前仍在队列中的申请数。入队加一，获得租约、超时或停机取消减一。直接获得和队满拒绝都不计 |
| `upstream_pool_wait_duration_seconds` | 无 | 每个实际排队者从入队到移出队列一次，含超时和取消。不含投递到池 strand 前的等待 |
| `upstream_connect_duration_seconds{upstream,result}` | 从申请租约前开始，到代理尝试结束，包含复用和传输，结果取自整次尝试 | 仅测新连接的异步 TCP connect 调用。排除 DNS、复用、排队和响应传输。result 表示建连结果，后续响应截断不会改变它 |
| `proxy_duration_seconds` | 无 | 每次进入代理处理函数到退出一次，含准入拒绝、排队、DNS、建连、尝试和流式写出。若返回本地错误响应，后续由 HTTP 会话写出这份响应的时间不在其中 |
| `http_request_duration_seconds{method,route,status_class}` | HTTP 请求处理耗时 | 保留。覆盖 HTTP 会话的响应写出，含本地路由 |
| `upstream_requests_total{upstream,result}` | 各次代理尝试及本地拒绝 | 保留。上游返回完整 503 时传输可为 success，HTTP 状态仍为 5xx |
| `rate_limit_requests_total{scope,outcome}` | Router 抓取时汇总各限流器 | 按实际检查在共享注册表累加。global 和 route 独立，同一请求可能检查两次。未启用时显示零。key_capacity 是 rejected 的子集 |
| `rate_limit_rejections_total{route}` | 按路由统计拒绝 | 保留。全局限流使用 global。并发准入或队满引起的 503 不计为限流 |
| `ready` | 固定为 1 | 抓取时使用与 /readyz 相同的就绪检查 |

例如同一条连接先后服务四个成功的代理请求，未排队时，代理总耗时增加四次，建连耗时增加一次，等待耗时不增加。若 A 的 TCP 连接已建好却在发头前断开，GET 切换到 B 成功，一次代理调用可以有两次上游尝试。两条连接都是新建时，两个建连结果都可以是 success。

## 仪表盘迁移

原 `upstream_connect_duration_seconds` 既包含复用又按尝试结算，与任何一条新时序都无法一一对应。跨版本部署、轮换或回退时按版本、抓取目标和独立时窗分别保存，避免将升级前后的同名桶、成功率和重启前后计数混在一个时间窗口内。下式估算代理处理函数耗时的 P99，不是客户端端到端延迟：不含调用代理前的请求解析、路由/共享限流等待，也不含由 HTTP 会话后续写出本地错误响应的时间，客户端还可能经历网络与读取等待。端到端验收以完整响应的客户端计时为准。

```promql
histogram_quantile(0.99, sum by (le) (rate(pulsegate_proxy_duration_seconds_bucket[5m])))
```

定位池竞争时同时查看当前等待者和等待耗时的样本数。仅看瞬时 gauge 可能错过两次抓取间的短排队。

```promql
sum(pulsegate_upstream_pool_waiters)
sum(rate(pulsegate_upstream_pool_wait_duration_seconds_count[5m]))
```

查看按端点划分的成功建连延迟时排除 TCP 失败。连接复用充分时样本可能很少。

```promql
histogram_quantile(0.99, sum by (upstream, le) (rate(pulsegate_upstream_connect_duration_seconds_bucket{result="success"}[5m])))
```

标签顺序由库决定，消费端按标签名匹配。upstream 使用配置中的端点或固定的 unavailable，route 使用路由名。请求 ID、查询参数、客户端地址和限流键不进入标签。并发抓取时各指标的更新时刻可以不同，核对最终计数前应等待请求完成。

## 共享限流

- `pulsegate_shared_limit_total{outcome}` 的 allowed、rejected、error、timeout、busy 分别记录放行、额度耗尽、依赖或协议错误、超时、挂起数已满。fallback 额外记录沿用本地限流的次数，与故障计数有重叠。统计总检查数应排除 fallback。外部取消不算配额决策。
- `pulsegate_shared_limit_pending` 是当前进程内已取得槽位的检查数。连接和读取等待都占用槽位，取消完成后释放。
- `pulsegate_shared_limit_duration_seconds` 从取得槽位到释放，含解析、连接、脚本和响应，含失败和取消，不含 busy。单看 Lua 在 Redis 内部的开销可用独立实验库的 `INFO commandstats` 对照 EVAL 调用次数和耗时。
