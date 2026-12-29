# HTTP/1.1 上传：支持什么，怎样验证

有些客户端在产生完整个文件前并不知道它有多大。本版让反向代理可以边接收请求体、边把已收到的部分交给上游，而不必先在网关攒齐整个文件。它不等于取消大小限制，也不等于网关与上游同时双向读写。

## 客户端与上游的约定

| 请求情形 | 反向代理行为 |
| --- | --- |
| 已知 Content-Length | 保留固定长度语义。超过 16 KiB 的请求体分段转发；较小且没有 Expect 的请求体保留原有缓冲路径。 |
| Transfer-Encoding: chunked | 增量解码，交给上游时重新生成合法的分块，而不保证保留原分块边界。仅正常读完才向上游写结束块。通过语法校验的普通 trailer 被丢弃，不做端到端传递。 |
| Expect: 100-continue | 入站 HTTP/1.1 的请求通过准入、确实需要等客户端继续发时，本跳最多回一次 100，不指望上游替它回。已有全部请求体时不必再回 100；不支持的期望返回 417。 |
| 上游读得慢 | 每读出一段就等待对应的上游写完成，然后才再读下一段。已到手的前缀不用等到凑满一段才发送。 |
| 上传中断、越过请求体上限或超时 | 已经发出的前缀无法撤回。未完成的上游连接不能归还作复用，也不会自动换个上游重传请求体。业务需要事务语义时，仍须由后端保证。 |

16 KiB 是单次交付的**解码后请求体切片**上限，不是单连接或进程总内存上限；解析输入缓冲、协议头、内核及 TLS 缓冲仍会占用空间。此约定针对配置好的反向代理路由；本地应用处理器可能仍需先收齐请求体。既有大小、空闲读和代理总时限继续生效。

**不支持完整的上游提前响应/全双工。** 代理在本次上传转发完成后才开始读取上游最终响应。例如，上游收到头部就返回 413 并停止读取，客户端不能指望在自己上传完成前立刻收到这份上游 413。写入阻塞、上游关闭或超时也可能先结束代理请求。这与网关自己检测大小上限时直接拒绝是两回事。

实现定位：[解析请求体](../src/http/http_parser.cpp) → [会话逐段读](../src/http/http_server.cpp) → [处理器选择](../src/http/router.cpp) → [代理逐段写及最终响应](../src/http/reverse_proxy.cpp)。

## 怎样复用这次验收

在实际构建产出的网关二进制上运行真实 CLI 测试。测试在回环地址启动上下游并临时生成证书，无需部署外部服务。下面只选新上传的六项，不替代全套回归：

```sh
python3 tests/integration/https_cli_test.py /path/to/built/pulsegate "$(command -v openssl)" \
  HttpsCliTest.test_streaming_upload_http \
  HttpsCliTest.test_streaming_upload_tls \
  HttpsCliTest.test_upload_expectation_is_served_once_after_admission \
  HttpsCliTest.test_partial_upload_discards_lease_without_retry \
  HttpsCliTest.test_streamed_oversize_chunk_stops_before_payload_and_recovers \
  HttpsCliTest.test_body_idle_timeout_releases_incomplete_upload
```

检查的不只是最终正文：上游收到前 4096 字节后，测试客户端才继续发剩余内容。如果网关只是把整个请求缓存在本地，双方都会等待，不能通过这道检查。慢上游和中断用例分别针对背压、连接处置与重试边界。本组不测生产容量、吞吐或延迟。

## 本轮验证边界

[PR #85](https://github.com/Yjjvae/pulsegate/pull/85) 从 HTTPS 主线 `4673d70` 分成两步审阅：`96eead9` 加入严格的请求解析，`4d1d8b3` 加入有界转发。合入主线的提交是 `047c933`。它与最终被测提交 `4d1d8b3` 的 Git tree 相同（`5d106a0`）；这是同一份产品代码，提交号不同来自 squash 合并。

| 验证 | 结果及适用范围 |
| --- | --- |
| 功能与内存检查 | 候选 Debug 203/203、定向 ASan+UBSan CLI 19/19。独立检查覆盖定长与分块请求、慢读、提前收到前缀和中断后的连接处置；不代表已验证提前最终响应或生产吞吐。 |
| [常规 PR CI](https://github.com/Yjjvae/pulsegate/actions/runs/52448825838) | 6 个适用作业全部通过。普通 PR 跳过 TSan，这一轮不计作 TSan 通过。 |
| [同一候选的手动完整 CI](https://github.com/Yjjvae/pulsegate/actions/runs/52448827525) | 7/7 作业通过。其中 Clang TSan 在 Ubuntu 24.04、开启 Redis、遇到报告即失败的配置下，CTest 215/215 通过，包含执行真实客户端请求的 `HttpsCliTest`。 |
| [合并后主线 CI](https://github.com/Yjjvae/pulsegate/actions/runs/52450224296) | 主线 `047c933` 的 6 个适用作业全部通过；TSan 按 push 策略跳过，完整 TSan 见上一行。 |

**保留一次旧工具链报告。** 本地第一次 GCC 定向运行 5/6、Clang 19 CLI 18/19；Clang 未通过的是原有的明文 HTTP GET，不是新增上传用例。同一 Clang 19.1.7 / Boost 1.83 / Debug TSan 环境下，旧 HTTPS 版本和上传版本后来分别通过同一旧 GET 检查 10/10，新上传六项另跑 6/6。一个不含网关、网络或 TLS 的最小 Boost executor 共享所有权对照也产生了相同签名：析构删除与 `ref_count_down` 原子递减冲突，依赖使用 release 递减和 acquire fence。这是工具链/依赖相关的线索，不证明网关绝无竞态。完整 CI 的通过没有抹去首次报告，也没有新增抑制器或放宽退出条件。

下次发布时，用实际候选提交执行[仓库 CI](../.github/workflows/ci.yml) 的定时或手动完整 TSan，并保存 run 链接。不同调用栈、新增路径回归或资源泄漏须单独处理。Docker 单机与 K3s 多机的综合验收另计，本记录不是部署或性能验收结果。
