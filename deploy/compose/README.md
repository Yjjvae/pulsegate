# D3 单机 Compose 发布

这是现行的 ECS 单机模拟上游演示发布操作，使用 Docker 本机镜像；默认开发仍用仓库根目录的 Compose。当前生成器和健康检查只支持一个网关及两个 mock 上游，不是 Redmine/真实业务、多副本或共享配额的生产发布工具。真实业务接入、共享配额兼容回退及恢复时长判据见[验收计划](../../docs/acceptance-plan.md)，旧演练证据见[远端工作记录](../../docs/pulsegate-remote-plan.md#d3)。

远端独立检出路径、职责及结果归档按[目录布局](../../docs/pulsegate-remote-plan.md#remote-layout)和[交接证据规范](../../docs/pulsegate-remote-plan.md#remote-evidence)执行；开机前核对资源、额度、保留制品及验收目标。部署工具依赖 Linux、systemd、Docker Compose v2、Bash、flock、Git、Python 3、PyYAML 和 curl。运行 `python3 deploy/compose/test_release.py` 验证生成模板和正文检查。

## CI 验证

从源码根目录运行 `bash .github/scripts/check-deployment.sh`（Linux、Docker Compose v2、Docker daemon、系统 Python 3 和 `python3-yaml`）。它检查三个发布脚本语法、独立版本生成/校验/健康正文测试、默认/Redis/监控 Compose 配置，并使用监控编排指定的 Prometheus 镜像运行一次性离线语法检查容器；不启动发布服务，不连接 ECS，不使用业务凭据。普通非文档变更的 Docker CI 在此检查通过后，仍构建并运行默认 demo，核对完整代理正文、模拟上游停止后的持续请求及指标。仅文档变更仍按现有 CI scope 规则处理。此 CI 不能替代真实业务、双实例、恢复时长或兼容回退验收。

## 准备版本

使用同一提交的干净独立检出，在构建机源码根目录运行。跨机先用 docker save/load 传输两个镜像并校验归档。分别记录被测源码和部署工具版本、两个实际镜像 ID/摘要、配置及校验值。保留上一版标签、镜像和配置，禁止复用标签覆盖旧镜像。

```bash
set -eu
git status --short
sha=$(git rev-parse HEAD)
docker build --target runtime -t "pulsegate-ecs/gateway:${sha:0:7}" .
docker build --target mock-upstream -t "pulsegate-ecs/mock:${sha:0:7}" .
```

管理员在服务器审核过的 deploy/compose 目录执行以下命令。checkout 指向同一提交的独立源码目录。工具、版本目录和服务单元由管理员控制，禁止普通用户写入。生成器从 Git 读取默认 Compose 和 YAML，并记录已加载镜像的实际 ID。构建者负责确认镜像与源码一致。它生成独立项目 `pulsegate-ecs`、网关唯一宿主机映射 `127.0.0.1:8080:8080`，并只读挂载版本配套的 `gateway.yaml`；`check` 复查清单、项目名、完整端口映射和镜像 ID。不要直接用根开发编排（`8080:8080` 未限制宿主地址）启动远端服务。

```bash
set -eu
sha=$(git -C "$checkout" rev-parse HEAD)
release=/opt/pulsegate/releases/$sha
install -d /opt/pulsegate/releases
python3 prepare.py "$checkout" "$release"
install -m644 pulsegate-demo.service /etc/systemd/system/
systemctl daemon-reload
```

首次安装在没有 current 时先运行 `(cd "$release" && bash check)`，再执行 `ln -s "$release" /opt/pulsegate/current` 和 `systemctl enable --now pulsegate-demo`。首次失败没有前版可恢复；停止失败实例并保留诊断。

## 切换与回退

现有健康实例运行 `bash activate "$sha"`。脚本在独占锁内先复验上一版、预检候选配置，切换 current 后由 systemd 启动并核验健康端点和代理正文。普通重启仅执行文件、端口与镜像检查及启动后验收。预检不通过时保留原服务；切换后失败时保存日志至 attempt 目录并尝试恢复先前版本，命令仍返回非零，须确认实际恢复的版本、镜像 ID、配置和代理正文，不能把自动回退尝试当作成功。手工回退传入保留的版本目录名。单机切换允许短暂停机，断电和旧镜像丢失需人工处理。

不要原地编辑已生成或启用的版本目录（包括 `gateway.yaml`），也不要覆盖已保留的镜像标签；这会破坏校验清单或回退证据。静态配置修改与源码变更按新候选及配套配置独立准备、预检和切换。演示健康检查包含重试，仅能证明模拟业务复验，不用于估算持续请求中断；操作用时、无重试采样与真实业务验收按[验收计划](../../docs/acceptance-plan.md)实施。

通过 SSH 将云端回环 8080 转发至本机回环 28080（示例假定已配置 SSH 别名 `pulsegate`）：

```bash
ssh -N -L 127.0.0.1:28080:127.0.0.1:8080 pulsegate
```

验收时检查 /livez、/readyz、/api/hello 的完整预期正文，结合 /metrics 确认双上游有成功请求。远端服务保持回环绑定，只在可信 SSH 隧道访问；未独立评审前不暴露公网网关端口、监控或真实上游。旧同机 Registry 是[历史演示](../../docs/pulsegate-remote-plan.md#d3)的过渡方案，仅在确实存在旧环境时先切换到本地镜像版本、确认可回退，再考虑停用。
