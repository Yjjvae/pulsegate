# D3 单机 Compose 发布

个人 ECS 演示使用 Docker 本机镜像。默认开发仍用仓库根目录的 Compose。部署工具依赖 Linux、systemd、Docker Compose v2、Bash、flock、Git、Python 3、PyYAML 和 curl。运行 `python3 deploy/compose/test_release.py` 验证生成模板和正文检查。

## 准备版本

使用同一提交的独立检出，在构建机源码根目录运行。跨机先用 docker save/load 传输两个镜像并校验归档。保留上一版标签、镜像和配置，禁止复用标签覆盖旧镜像。

```bash
set -eu
sha=$(git rev-parse HEAD)
docker build --target runtime -t "pulsegate-ecs/gateway:${sha:0:7}" .
docker build --target mock-upstream -t "pulsegate-ecs/mock:${sha:0:7}" .
```

管理员在服务器审核过的 deploy/compose 目录执行以下命令。checkout 指向同一提交的独立源码目录。工具、版本目录和服务单元由管理员控制，禁止普通用户写入。生成器从 Git 读取默认 Compose 和 YAML，并记录已加载镜像的实际 ID。构建者负责确认镜像与源码一致。

```bash
set -eu
sha=$(git -C "$checkout" rev-parse HEAD)
release=/opt/pulsegate/releases/$sha
install -d /opt/pulsegate/releases
python3 prepare.py "$checkout" "$release"
install -m644 pulsegate-demo.service /etc/systemd/system/
systemctl daemon-reload
```

首次安装在没有 current 时先运行 `(cd "$release" && bash check)`，再执行 `ln -s "$release" /opt/pulsegate/current` 和 `systemctl enable --now pulsegate-demo`。首次失败没有前版可恢复。

## 切换与回退

现有健康实例运行 `bash activate "$sha"`。脚本在独占锁内预检配置，切换 current 后由 systemd 启动并核验健康端点和代理正文。普通重启仅执行文件、端口与镜像检查及启动后验收。切换失败时保存日志至 attempt 目录，恢复先前版本，仍返回非零。手工回退传入保留的版本目录名。单机切换允许短暂停机，断电和旧镜像丢失需人工处理。

通过 SSH 将云端 127.0.0.1:8080 转发至本机 28080。验收时检查 /livez、/readyz、/api/hello，结合 /metrics 确认双上游有成功请求。旧实验环境应先切换到本地镜像版本，确认回退正常再停用同机 Registry。
