# A3.5 公平对照运行候选（未授权实测，NOT READY）

这是一份最小可复现的**源代码/预检候选**，不是已完成的 A3.5。保持前期双审计划 SHA `f7a8b293b5edafd852e3b2e35e0fc2d6b492598b4a14d33fb7dfb2f47d7b3699` 的六组 78 轮、直连控制、真实业务先验和失败护栏。不复制历史实测数字或证据，不以 T2 实验候选替代主线，不改变产品源码、配置或主分支。A3.5 对照并非 A4 发布硬门槛。

## 前门

1. A3.1 真实浏览器／双实例、A3.2 权限及附件 SQL 和正文、A3.3 故障与恢复／回滚、A3.4 长稳和监控均按各自实际验收结论关闭。当前不能从既有部分证据推定这些前门通过。共享限流回退缺少可用兼容制品时保留该范围阻断。若这些试验改变产品源，先重新锁最终验收候选并独审；此处指定项目 `2c695443a9acc9a338aa02ebf42b1cd8b8c5b55c` / tree `be4a67804c30012baf2462c3efdeb7f232973cc1`，不是尚未确定的未来正式版。
2. 真实业务仅在获准合成独立 Redmine 测试环境，以同唯一 logical origin、同已验身份／fixture／持久化口径，由应用直连、最终 PG、Nginx 依次核对认证、实际 Cookie/CSRF/重定向、已知记录、已验证附件摘要、确切新请求日志关联及 SQL。写入仅限已有获准合成范围，不能重演未批准 CRUD。真实 Nginx arm adapter 尚未实现；绝不把此合成流量当真实业务证明。真实 origin、Host/X-Forwarded-*、方法/日志的差异须先关闭；不得伪造客户端或关 CSRF。A3.5 实际执行前再确认相应 adapter 与应用拓扑已独审。
3. 原 ECS 独占同一 4CPU/8GiB 主机，固定 Ubuntu24 rootfs/GCC13.2、Go1.22.2 实际4/4 无显式 GOMAXPROCS；当前无 quota/high/throttle，host identity/cgroup/两边界资源与原 owner-proof（复用经过实际验证的 `host_observation.py`）严格复核。禁止生产、DockerHub 未知镜像、改网络/SG/权限、与其他A线/Codex/编译同跑。实际可用制品 SHA 同一候选，PG Release Redis OFF；若已有真正同ECS/同源码/同配置、可核 ELF 的验收制品可复用，否则仅在独立准备窗获准一次构建，不能将WSL旧制品混作ECS构建证据。

## 可信 Nginx 来源与构建（尚未执行）

- 当前官网稳定候选 **1.30.9**，mainline 1.31.11，2026-12-09 安全修复；[下载](https://nginx.org/en/download.html)、[安全记录](https://nginx.org/en/security_advisories.html)、[签名公钥](https://nginx.org/en/pgp_keys.html)。官方 GitHub tag `release-1.30.9` 实际 annotated object `2c6218d881659ebe84bcdcfe3cab197ae50a4381` → `21dca23bb2faa1addffc4ba9b8fa0ff0e41f0a25`（实际 ls-remote+GitHub API）；与官方发布页版本一致，但 annotated tag `verification=false/unsigned`。不冒充 PGP 验签或源码 tar hash。
- 以后明确获准时，优先同一官方源 `https://nginx.org/download/nginx-1.30.9.tar.gz` + `.asc`、官方发布密钥页中实际 signer full fingerprint。独立先核可达性（HTTPS正常、无未知镜像源）。在私有临时 GPG home 核官方公钥指纹及签名有效，保留 `VALIDSIG`、完整指纹、实际 tar/asc SHA、字节和获取位置，独审后才实际构建。当前没有下载任何源码/签名，故 `SOURCE-LOCK.json` 有意保留 null。若官方源不可达，以同官网列出的 GitHub repo 恒定 commit/tree 作**另行预锁/审批**的不同来源证明（标签无签名，不能声称 tar 验签），或可信可达本机获取官方签名制品后经已有严格SSH转运；不增加代理、SG或第三方镜像服务。ECS此前GitHub exact fetch可达，Nginx官网/ECS当前可达性尚未实测。不需DockerHub拉Nginx。
- 候选一次 Release 构建：同 Ubuntu24/GCC13.2 私有环境，以签名核过的新源码目录、无新安装/系统修改；先全 tar 成员 canonical/no traversal/no特殊成员校验（如有未知需审），执行官方 [configure](https://nginx.org/en/docs/configure.html) 方案 `./configure --prefix=/home/pulsegate/nginx-prefix --with-cc=gcc --with-cc-opt='-O3 -DNDEBUG' --without-http_rewrite_module --without-http_gzip_module`，`make -j2`，只收 `objs/nginx`，不用 `make install`。不依赖 PCRE rewrite 或 zlib gzip；只需纯 HTTP prefix/pass/deny，不用 TLS/正则/压缩模块。保存实际 configure/compile flags、版本 `nginx -V`、工具链、依赖、ELF SHA、所有日志与退出；不得为通过临时改 flags。正式 `-t` 实际通过才开始试验。未在当前云执行configure/build，官方模块可用性需目标实证。

## 同一非零UID隔离（必要新增兼容前门）

旧 T2.1 `--map-root-user` 仅映射自身 UID 为内0，并设置 setgroups=deny。Nginx 官方源码 [`ngx_worker_process_init`](https://github.com/nginx/nginx/blob/21dca23bb2faa1addffc4ba9b8fa0ff0e41f0a25/src/os/unix/ngx_process_cycle.c) 在 `geteuid()==0` 调用 worker setgid/initgroups/setuid；单映射默认 nobody 无法映射，不能强开 root worker/单进程或更换服务语义。候选 `run-isolated-a35.sh` 以原经验证 wrapper 的 rootless mount/PID/net/chroot + trusted absolute chroot + ro rootfs/own stage/tmp + sole lo 保持安全隔离，唯一变化 `--map-current-user --keep-caps`（装配 namespace 用），chroot 内现有可信 setpriv `--no-new-privs --bounding-set=-all --inh-caps=-all --ambient-caps=-all` 运行**所有三臂共同内非零 UID/GID**。driver 实核 PID1、UID/GID 非零、CapInh/Prm/Eff/Bnd/Amb 全0、NoNewPrivs1、loopback和空 IPv4/IPv6主路由。目标必须另行独审实际无负载隔离/uid_map/gid_map/实际 setpriv+mount+chroot 工具身份及退出后无own进程；此候选 shell 仅 `bash -n` 通过，**未实际创建namespace或运行 Nginx**。参考 [util-linux unshare](https://man7.org/linux/man-pages/man1/unshare.1.html)。若非零UID方式不可行，停，不扩大权限，不临时修改用户映射或系统。无需同时设计Docker替代平台。

## 预锁合成 78 轮

`schedule.json` 由 `plan_a35.py plan` 确定性生成。前四组 4KiB×1、4KiB×100、64KiB×100、256KiB×100 reuse，各 D3 → PG/N-S: AB BA AB → D3 =12；后两组 1MiB ×100 reuse 和慢读512KiB/s/客户端，各 D3 → PG,N-S,N-B: ABC/CAB/BCA → D3 =15。**组6三种代理和前后六次D全部同慢读节奏**。N-B只出现最后两组，N-S/N-B配置仅 `proxy_buffering off/on` 一行差别。

`nginx.conf.in` 只接受数字loopback frontend/backend端口，4 worker/master on/daemon off，512 worker_connections/共享 upstream zone/max_conns=clients，per-worker idle keepalive1（1c）或2（100c），100 requests/300s max-age/60s idle；与PG全局 pool idle8/max_reuses100/1s acquire/60s/300s不同，不能假称等价。连接复用、frame CL/TE和实际连接数须报告。代理 read/send/write5s、connect2s、下游idle15s；Nginx per-operation timeout不等于PG总10s，健康/重试策略不同（PG单upstream主动健康，Nginx固定 `proxy_next_upstream off`，ready独立 `/healthz`），所有探测非业务并单列。共用 fixture 5s warm/15s measure、complete+drain；无 cache/限流/TLS/sendfile/压缩；PG critical、Nginx access off/error crit。缓冲8KiB、8×8KiB、busy16KiB、temp0、`X-Accel-Buffering` 不允许后台改profile、上游HTTP1.1清除Connection、Host endpoint authority显式；不宣称原生默认性能或两个产品架构相同。所有监听均127.0.0.1；`location /` 拒绝其他路径。只在各轮独立私有cwd生成 config/temp dirs，`nginx -V/-t` 后启动4worker，`SIGQUIT` 等到 master 真实退出、逐owned backend PID无残留，超时/unknown fail closed 由外层PID namespace清理，不杀无关用户进程。

`a35_load.go` 从 T2.1 正式已验证 driver `eda7884e...` 保留共同 fixture、byte校验、暖测计数、TTFB sentinel、Go4/4、边界资源测量与PG配置。新增 `-server direct|pg|nginx-streaming|nginx-buffered` 与 `-mode reuse|slow-reader` 正交，Go和Python各锁完整78条；`backend_a35.go` 实际启动Nginx候选、PG1 worker process（4 I/O threads）与Nginx master+4worker的自有PID/starttick/父PID/cgroup identity跨时间验证、CPU ticks、RSS/PSS（不可读N/A）、逐进程VmHWM相加仅上界、FD、health/业务建连与客户端GotConn准确定义、实际 CL/chunked/close-delimited统计，Go load+fixture CPU分列。边界采样不在正式计量窗运行。Nginx无PG metrics，标N/A。共享 driver fixture读到EOF逐字节；计量包含请求最后排空。仅用同一最终编译driver SHA跑D/PG/N两profile，不复用旧不兼容driver或混历史数据。

## 当前可独立执行（纯预检）

```bash
python3 -B plan_a35.py plan | cmp - schedule.json
python3 -B test_plan_a35.py
python3 -B test_gate_a35.py
bash -n run-isolated-a35.sh
python3 -B plan_a35.py render-nginx --group 6 --server nginx-streaming --listen 18080 --upstream 19000
```

上述只输出计划/配置和纯合成检查；**不会打开socket/启动任何服务**。`gate_a35.py` 独立检查78个真实完整results及暖测计数、fixture/TTFB/资源shape，重算各组中位/范围、direct前后RPS绝对漂移≥10%或P99≥20%、重复RPS/P50/P99宽≥20%判不稳、非慢读组80%direct只提示可能的对照容量边界；慢读组仅给同512KiB/s pace的完成率比、capacity字段=null、A1差异 review only不授权复测。它只可用于独立原始证据中结构与稳定性检查，明确 `a35_overall_pass:null`；不能代替等效业务、真实源/artifact/flags、外层namespace/CGroup清理、真实命令+receipt+时间链/非慢读容量提示的解释。宿主噪声采样必须重用冻结 `host_observation.py`（原SHA不改）由独立外层接入每轮前后边界。**外层实际phase/coordinator/cleanup+原始归档接口与真实业务adapter未完成**；v2 Go 源码曾在独立 WSL 私有临时目录使用已存在 Go1.26.8 linux/amd64 仅作 gofmt、三项纯单元测试和本地编译校验（3/3 PASS、编译 rc0、仅校验 ELF 未执行）。v3 仅新增全客户端拒绝任何HTTP重定向（原3xx不能自动跟随变成fixture 200），含 readiness/metrics；新增无socket纯策略负例。Go 标准 Transport 对可重用连接上的安全GET可能透明重试，不将最终正确响应计数误称逐wire尝试数。v3 同一私有 WSL Go1.26.8、低优先 -p1/2核、复用本任务私有cache/tmp，60s timeout 纯测试，实际4/4（原三项加TestNoRedirect），45s timeout compile rc0，gofmt -l 无输出，校验ELF未执行。两版无依赖下载、listener、真实 gateway/Nginx/daemon 或性能测试。目标运行示意（尚不可运行/需preflight)：`driver -server ... -mode ... -bytes ... -clients ... -workers 4 -warmup 5s -duration 15s -trial ... -gateway <actual pinned ELF> -nginx-template <exact path> -nginx-template-sha256 <hex>`；D不得传gateway，N须模板锁。v2离线检查实际执行 `GOTOOLCHAIN=local GOENV=off GO111MODULE=off GOPROXY=off GOSUMDB=off GOMAXPROCS=2 go test -p 1 -v -count=1 -run ^Test a35_load.go backend_a35.go backend_a35_test.go`（另以独占新 cache/tmp、nice 10、180s timeout）；`go build -p 1 -o <private-check-ELF> a35_load.go backend_a35.go` （45s timeout）rc0；go test 中三项 TestScheduleCrossCheck/TestWireFraming/TestProcessIdentity 通过，gofmt -l 无输出。仅用于轻量构建验证的 GOMAXPROCS=2 不得泄漏到正式 driver（实际目标 Go1.22.2/default 4/4 仍需真实校验）。v3 两组纯 Python 共25/25、schedule重算逐字与 bash -n 实际通过。独立判读严格核固定error计数、所有fixture累计、新业务连接首见与TCP accept/健康探测的不同范围、TTFB≤完整延迟。每个 participant 的实际时钟区间须完全括住真实measure，采集单次最长100ms、UTC与monotonic elapsed差≤5ms、整边界最远前后各≤250ms；记录最大gap/实际采集时长，并核共同driver inner PID1、PG一个child或Nginx一个master+其四worker的真正父子与跨时间身份/cgroup稳定。单位CPU是包含短采集边界的计数差除以真实measure时长，不冒称严格只覆盖measure内部；比较时须保留每participant实际边界与其开销（Nginx五个 vs PG一个），外层宿主另行验证。原始TTFB/CPU/RSS/PSS/FD/连接等保留，最终报告层的分组统计/外层归档仍未完成。v3在上述重验后已再次冻结（25/25纯Python/schedule/bash-n也在WSL再次实际通过），待独立增量审，不算ECS运行。云中未找到真实Go/Nginx二进制，未安装或下载。

## 时长、推进与停止

固定78×20s最低 **26min 实际有效负载**。完整计量含在途尾、每轮启动/配置/退出/低扰动边界及归档；正常估约35–45min，不是已实测时长。外层保守每轮最多55s加阶段编排，按完整组12/15轮预算并另留≥5min核验归档；整矩阵保守上界超过单60min窗，允许在新独占窗从**下一完整未启动组**继续，不拼组或重复通过的阶段。真正Nginx build/签名预检、真实Redmine公平业务语义对照和A3.1–4先行均另耗时，当前不能承诺今夜完成全部A3.5；但可离线审稿、准备固定工具减少等待。任一资源/业务/实际受限能力/配置/环境安全不符不放宽，保留实际失败或部分证据，停并独审，不自动额外实验。用户须明确后续运行窗口，ECS唯一owner串行；当前仅公开源码候选，不推送前未经审查的或私人证据。
