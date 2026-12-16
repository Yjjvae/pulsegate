# D3 单机发布与自动回退

面向管理员维护的单机私有演示。沿用默认 Compose 中的双上游和健康检查。构建、发布和验收使用同一份源码提交。发布脚本独立于默认构建和 CI。宿主机需要 Bash、Python 3、PyYAML、curl、Git、util-linux、Docker Engine、Compose v2 和 systemd。运行 `python3 deploy/compose/test_release.py` 验证生成模板和正文检查。

## 信任边界

- 服务目录、发布工具和版本包由管理员维护，禁止普通 SSH 用户写入。Docker 和发布脚本有主机管理权限，禁止把未经审核的分支、脚本、Compose 或镜像作为管理员运行。发布前通过独立可信渠道核对包与校验值。
- 使用发行版签名软件源的 docker-registry 可执行文件。仅监听 IPv4 回环，使用本地 HTTP，没有账号鉴权。同机进程可读写仓库，仅适用于可信单用户主机。不要映射到公网。镜像使用完整 Git SHA 标签，发布时记录并锁定 Registry manifest 摘要，避免标签变动影响回退。保留上一个版本及镜像，仓库和 Docker 缓存共享磁盘故障域，另存离线镜像包。
- 单实例切换会短暂中断。自动回退覆盖脚本运行期间的启动、健康和正文检查失败。断电、SIGKILL、旧镜像丢失或旧版本也不健康时需管理员处理。服务启动后不做持续故障判定。

## 安装与准备

先将审核过的本目录放入管理员独占的目录。以下命令在该目录执行。将发行版提供的 registry 二进制安装为 `/usr/local/lib/pulsegate/docker-registry`，无需运行发行版的默认服务。

```bash
set -euo pipefail
install -d /opt/pulsegate/releases
install -m644 registry.yml /etc/pulsegate-registry.yml
install -m644 pulsegate-*.service /etc/systemd/system/
systemctl daemon-reload
systemctl enable --now pulsegate-registry
```

在指定提交的干净独立检出中用仓库 Dockerfile 的 runtime 和 mock-upstream 阶段构建。使用 `pulsegate-ecs/gateway:<前七位SHA>` 和 `pulsegate-ecs/mock:<前七位SHA>` 标签，跨机可用 docker save/load 传输。下列 checkout 是已验证的源码路径，输出目录必须尚不存在。跟踪审计时同时保存 refs、source.sha 和 SHA256SUMS。

```bash
set -euo pipefail
sha=$(git -C "$checkout" rev-parse HEAD)
release=/opt/pulsegate/releases/$sha
bash publish "$sha" > "$sha.refs"
python3 prepare.py "$checkout" "$sha.refs" "$release"
(cd "$release" && sha256sum compose.yaml gateway.yaml check health source.sha > SHA256SUMS && bash check)
```

首次安装在没有 current 的情况下运行 `ln -s "$release" /opt/pulsegate/current` 和 `systemctl enable --now pulsegate-demo`。没有前版时启动失败需手动停止候选服务和容器。

已有健康版本后运行 `bash activate "$sha"`。脚本使用独占锁，验证现有服务、候选校验和、端口、摘要和 YAML，之后切换 current。失败时在 `/opt/pulsegate/attempt.*` 保存日志并恢复原服务，再跑业务检查。回退成功也返回非零。手工回退使用同一命令并指定已验证的 D3 版本目录名。D2 可作为首次升级的自动恢复目标，依赖保留原有标签及校验文件。

## 验收

用 SSH 转发 `-L 127.0.0.1:28080:127.0.0.1:8080`，检查 /livez、/readyz、/api/hello 与 /metrics。准备两个独立候选副本，在生成校验和之前分别破坏 YAML 语法、把路径前缀从 /api/ 改为 /fault/。第一种应保持旧容器 ID；第二种应看到业务 404、发布非零退出和旧镜像恢复。最后切换正常候选，核对实际 Docker 镜像、正文、双上游成功计数和重启状态。故障样本不留在可选版本目录。
