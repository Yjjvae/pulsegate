# 下游 HTTPS（HTTP/1.1）

默认不变：没有 `server.tls` 时，PulseGate 在原监听端口提供明文 HTTP。需要 TLS 时，在同一监听器上显式配置证书链和私钥；该端口就只接受 TLS，不自动探测或回退到明文。它不是第二个监听端口。HTTPS 终止后仍走原来的解析、路由、配额、连接池与 HTTP/1.1 上游。配置例：

```yaml
server:
  listen_host: 127.0.0.1
  listen_port: 8443
  tls:
    certificate_chain_file: /etc/pulsegate/tls/fullchain.pem
    private_key_file: /etc/pulsegate/tls/privkey.pem
    handshake_timeout_ms: 5000
```

* 两个路径均为绝对路径。链文件为 PEM（叶证书在前）；私钥为可由网关运行用户读取的非交互式 PEM。私钥通过只读挂载等方式提供，不提交 Git，不烘焙到镜像。
* `pulsegate --check-config gateway.yaml` 不监听、不访问上游，但与启动一样会检查本地证书和私钥是否可读、叶证书是否处于有效期、证书公私钥是否匹配。此检查**不等于**客户端信任该 CA、域名匹配、吊销状态验证或保证证书不会于运行期间过期。
* 使用 TLS 1.2 及以上。客户端提供 ALPN 时只有 `http/1.1` 可协商；只提供 `h2` 会收到协商错误。不提供 ALPN 的传统 HTTP/1.1 客户端仍可用。没有 HTTP/2、h2c、WebSocket、CONNECT、mTLS、SNI 多证书或上游 HTTPS 支持。
* 握手计入 `server.max_connections`，不是额外的未限额连接池。握手有从开始算的总期限（默认 5000 ms，允许 1–60000 ms），不会因收到零星字节刷新。正常结束的 TLS 请求发送 `close_notify`，最多等待对端答复 1 秒。停机时已进入代理的请求仍按原有宽限期排空；尚未进入 HTTP 的握手、空闲读、超时及强制关停可以直接关闭底层连接。未被 TLS/HTTP 两层完整读出的请求不会因 TCP 断开而自动补齐。
* 上游的 `X-Forwarded-Proto` 由网关实际接收请求的传输方式生成，原客户端提供的转发字段不能覆盖它；`X-Forwarded-Host` 仍须配合明确的 `public_authority`。比较权威域时，HTTPS 把显式 `:443` 当默认端口、保留非默认的 `:80`；明文 HTTP 仍相反。如果 TLS 在外部 LB/Ingress 终止，网关实际接收明文，不能因此信任任意 `X-Forwarded-Proto: https`。
* 证书、私钥、监听方式及握手期限属于启动配置。SIGHUP 不能切换它们，也不会重读内容已被替换的同路径证书。轮换时先检查新文件，再重启或滚动替换实例。原来的 HTTP 探针若直接访问此端口，应改为 HTTPS 探针。

真实入口回归：`ctest --preset debug -R '^(HttpsCliTest|ConfigCliTest)$' --output-on-failure`。测试在临时目录生成证书，使用真实回环 TLS 客户端、网关进程及明文 HTTP 上游；不需要业务私钥。本验证关注协议和生命周期正确性，不衡量握手速率或 TLS 吞吐。

<a id="container-deployment"></a>

## 容器部署

### 单机 Compose

使用 Compose v2.24.4+ 的[HTTPS 覆盖文件](../compose.https.yaml)，复用默认演示的 runtime 和两个 mock 上游。不修改原 `compose.yaml`。HTTPS 变体仅映射宿主机 `127.0.0.1:8443` 到容器 TLS 监听端口 8080；覆盖文件会替换而不是追加原端口映射。仅用于隔离演示，确认项目名与端口未被占用。

两个容器变体都将证书目录单独挂载为 `/etc/pulsegate-tls`，避免 Kubernetes ConfigMap 与 Secret 的嵌套挂载；上方通用 YAML 示例不限制部署时选取的绝对路径。先在仓库外准备绝对路径 `PULSEGATE_TLS_DIR`，其内含证书链 `fullchain.pem`（包含客户端所用名称/IP 的 SAN）和非交互私钥 `privkey.pem`，并让运行用户 UID/GID 10001 能遍历目录、读取文件。Linux 上可在专用证书目录令组为 10001、目录权限 0750、私钥权限 0640；不扩大到全员可读。使用 rootless/user namespace 时核对实际映射。客户端 CA 文件应独立提供，不能简单关闭证书校验。

```bash
: "${PULSEGATE_TLS_DIR:?Set the absolute certificate directory}"
: "${PULSEGATE_CA_FILE:?Set the trusted CA file for the demo client}"
export PULSEGATE_TLS_DIR
c() { docker compose -p pulsegate-https -f compose.yaml -f compose.https.yaml "$@"; }
c config
c build
c run --rm --no-deps gateway --check-config /etc/pulsegate/config.yaml
c up -d --no-build --wait
curl --noproxy '*' --fail --http1.1 --cacert "$PULSEGATE_CA_FILE" https://127.0.0.1:8443/livez
curl --noproxy '*' --fail --http1.1 --cacert "$PULSEGATE_CA_FILE" https://127.0.0.1:8443/api/hello
c logs --tail=10 gateway
```

以上 URL 假设证书 SAN 包含 127.0.0.1；有 DNS SAN 时使用对应名称与回环解析。核对最终编排仅有上述回环端口且 YAML 与 TLS 目录均只读。业务请求应为 200 且正文逐字节匹配 `hello from mock upstream
`。以上构建适合本地源码演示，不等于正式制品交付；正式发布复用同一个已验收的镜像摘要，而非在目标节点重新构建。完成后仅对本次独占项目执行 `c down`。

### Kubernetes / K3s

[现有示例](../deploy/kubernetes/README.md)的 HTTPS 变体在 `deploy/kubernetes/https/`，保留 ClusterIP、两副本、排空和原 Service 端口名称，仅替换 ConfigMap 引用、挂载只读 TLS Secret、使用 HTTPS 的 startup/readiness/liveness 探针。Kubelet HTTPS probe 不检查 CA 或名称；它们不能替代集群内客户端的真实信任和代理正文验证。

遵循既有指南，先准备隔离的 context、独占 namespace 和已验证且每节点可获取的 runtime/mock 制品。先本地渲染完整 Deployment，再在独立 release 文件副本中固定真实镜像摘要和新版本的 ConfigMap/Secret 名称；不要把下面的演示标签当作正式制品身份，也不要直接 apply patch 文件。为 TLS 配置指定包含实际测试服务名称的证书，保持两个副本使用同一对应证书链和私钥。下例变量只指向专用测试 namespace 与仓库外证书文件：

```bash
set -euo pipefail
: "${KUBE_CONTEXT:?Set the isolated test context}"
: "${TEST_NS:?Set the reserved isolated namespace}"
: "${PULSEGATE_TLS_DIR:?Set the absolute certificate directory}"
k() { kubectl --context "$KUBE_CONTEXT" --namespace "$TEST_NS" "$@"; }
# Render without accessing the cluster; inspect and pin the concrete image before applying.
rendered=$(mktemp)
kubectl patch --local --type=strategic -f deploy/kubernetes/deployment.yaml \
  --patch-file deploy/kubernetes/https/deployment.patch.yaml -o yaml > "$rendered"
# This example uses the already prepared mock and Service in a new, dedicated namespace.
# Refuse to replace an existing Deployment with a different transport protocol.
existing=$(k get deployment pulsegate --ignore-not-found -o name)
test -z "$existing"
k create secret tls pulsegate-tls-v1 --cert="$PULSEGATE_TLS_DIR/fullchain.pem" \
  --key="$PULSEGATE_TLS_DIR/privkey.pem"
k patch secret pulsegate-tls-v1 --type=merge -p '{"immutable":true}'
k apply -f deploy/kubernetes/https/configmap.yaml
# The existing mock and Service resources must be ready per the base instructions.
k apply --dry-run=server -f "$rendered"
k apply -f "$rendered"
k rollout status deployment/pulsegate --timeout=120s
# After retaining the exact reviewed deployment in its release directory, remove this temporary copy.
rm -- "$rendered"
```

上述临时渲染文件是公开清单，不含证书内容；先核对别名、实际镜像及完整卷路径再 apply。Secret 私钥文件权限为 0440，Pod fsGroup 10001，不使用 root 读取私钥；启动失败先核对实际非 root 进程可读性。滚动轮换需保留旧 Secret、配置及对应镜像，不能删除再以旧名重建。**不要将明文和 TLS 的 Pod 混在同一个普通 Service 中做无缝升级**；上线协议切换使用独立部署入口或安排明确的停机窗口。业务验收须通过集群内实际 Service 和两个 Pod 做可信证书的 HTTPS 请求，使用正确名称/SAN 并核对真实正文；端口转发只连接所选 Pod，不能证明多实例流量分布。回退到明文需恢复相应客户端协议与探针，并不等于透明 HTTPS 回退。
