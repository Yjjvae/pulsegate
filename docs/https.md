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
