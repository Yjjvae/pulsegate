# Docker Compose 本地演示

[默认编排](../compose.yaml)运行一个网关和两个模拟上游。宿主机无需安装 C++ 工具链。需要共享限流时，使用独立的[双网关实验](benchmarks/p5-redis-quota.md)。远程模拟上游演示及回退使用[单机 Compose 发布指南](../deploy/compose/README.md)，可选监控见[单机监控指南](../deploy/monitoring/README.md)；真实业务与共享配额发布按[验收计划](acceptance-plan.md)单独验证。

## 1. 检查环境

在仓库根目录确认 Docker Engine 和 Compose v2 可用，并检查默认配置。下列命令默认加载当前演示检出中的 `compose.yaml`；如果使用仓库根目录下另命名的本地编排副本，须为以下所有 `docker compose` 命令加上同一个 `-f` 参数，不能检查或修改未被实际加载的文件。使用独立演示检出时不要将本机配置改动提交。

```bash
docker --version
docker compose version
docker info
docker compose config -q
```

`docker info` 应显示服务端信息。若无法访问 Docker 守护进程，先检查本机服务和账户权限。`docker compose config -q` 只校验编排，不启动容器。

## 2. 最快启动

默认 `compose.yaml` 中的 `8080:8080` 未指定宿主机绑定地址，不等同于仅监听回环；只在受控本地环境使用。仅供本机调试时，在本地演示的编排副本中将 gateway 唯一的端口映射替换为 `127.0.0.1:8080:8080`，检查最终 `docker compose config` 的端口列表，确保没有额外全接口映射；不要将默认开发编排直接用作远端服务。

执行：

```bash
docker compose up --build -d --wait
docker compose ps
```

第一次会下载 Ubuntu 基础镜像、安装构建依赖并编译，耗时较长；后续未改动相关文件时会使用缓存。`-d` 表示在后台运行。

预期会看到三个服务：

| 服务 | 作用 | 宿主机端口 |
| --- | --- | --- |
| `gateway` | PulseGate 网关 | `8080` |
| `upstream-a` | 第一个演示上游 | 不暴露 |
| `upstream-b` | 第二个演示上游 | 不暴露 |

等待 `upstream-a`、`upstream-b` 变为 `healthy` 后，验证网关：

```bash
curl --noproxy '*' --fail http://127.0.0.1:8080/livez
curl --noproxy '*' --include http://127.0.0.1:8080/api/hello
```

第一条应输出 `alive`。第二条应得到 HTTP 200，正文为 `hello from mock upstream`（末尾换行）。多执行几次第二条，可在日志中观察请求被转发给两个上游。本地健康接口不证明实际代理成功；使用 `docker compose port gateway 8080` 核对运行中的端口映射，确保与预期绑定一致。

## 3. 看日志与排错

```bash
# 持续查看网关日志，Ctrl+C 只退出日志，不停止服务
docker compose logs -f gateway

# 查看全部服务最近 100 行日志
docker compose logs --tail=100

# 查看容器状态、健康检查和退出码
docker compose ps
```

启动失败时，先执行 `docker compose logs --tail=100`。端口 `8080` 被占用时，可在本地编排副本中选择未占用的宿主机端口，例如仅供本机访问时用 `127.0.0.1:18080:8080` 替换原映射，并核对展开后的配置；随后以 `http://127.0.0.1:18080` 访问，下文的宿主机端口也随之调整。

## 4. 修改配置后重启

本地演示的 gateway 用 Docker 内置 DNS 解析 Compose 服务名，`dns: ["127.0.0.1"]` 将未命中的查询留在容器内，避免停机后对已消失的服务名反复查询宿主 DNS。要连接外部域名，先移除 gateway 的 `dns` 覆盖并重新创建容器。

Compose 将 `config/pulsegate.docker.yaml` 以只读方式挂载到容器的 `/etc/pulsegate/config.yaml`。因此可以首次复制一份本地配置，再修改；已有本地配置时保留它：

```bash
test -e config/pulsegate.local.yaml || cp config/pulsegate.docker.yaml config/pulsegate.local.yaml
```

接着将本地编排副本中 gateway 的挂载路径改为 `./config/pulsegate.local.yaml:/etc/pulsegate/config.yaml:ro`。确认两个上游已启动并健康；若尚未启动，按第 2 节准备。首次需要构建镜像，或者改动 C++ 代码、`Dockerfile`、CMake 或依赖时，先运行 `docker compose build gateway`；改动 mock 上游时按第 2 节独立重建/重启对应上游并再次确认健康。仅修改 bind mount 内的 YAML 不需要重新编译，但静态配置需要重启进程；此处使用显式重新创建容器，确保重新挂载并加载新文件。普通 `docker compose up -d gateway` 可能复用原容器，不保证重新加载配置。

```bash
docker compose config -q
docker compose run --rm --no-deps gateway --check-config /etc/pulsegate/config.yaml
```

确认两项预检成功并核对 `docker compose config` 的有效挂载和端口后，再显式替换 gateway；这可能造成短暂停机，仅适用于本地演示。

```bash
docker compose up -d --force-recreate --no-deps --wait gateway
docker compose ps
docker compose port gateway 8080
curl --noproxy '*' --fail --retry 5 --retry-connrefused http://127.0.0.1:8080/readyz
curl --noproxy '*' --fail http://127.0.0.1:8080/api/hello
docker compose logs --tail=20 gateway
```

确认运行中端口与预期一致、就绪返回 200、真实模拟代理返回完整 200 与正文 `hello from mock upstream`（末尾换行），并结合日志确认上游和本次配置的预期行为。如果改了业务路由，改用对应真实代理路径和预期正文；预检成功或单独就绪检查不能替代业务验证；上述就绪重试仅用于冒烟，不用于中断时长测量。应用静态配置的边界见[网关配置说明](gateway.md#yaml-配置)。

`config/pulsegate.local.yaml` 已被 `.gitignore` 忽略，适合放不应提交的本机地址与调试参数。不要把本地编排中的地址、挂载改动或真实环境配置误提交。远端版本目录不得按此方法现场编辑已校验文件，参见[发布指南](../deploy/compose/README.md)。

## 5. 停止与清理

日常停止演示环境：

```bash
docker compose down
```

这会停止并删除本项目创建的容器和网络，不会删除源代码或 Docker 镜像。若需要连本项目镜像也重新构建，可额外执行：

```bash
docker compose build --no-cache
```

`--no-cache` 会明显变慢，只在怀疑缓存导致问题时使用。

## 6. 这套容器化做了什么

```text
Dockerfile 的 build 阶段
  Ubuntu + CMake + Boost + 编译器 → 编译 Release 版 pulsegate
                                      │
                                      ▼
Dockerfile 的 runtime 阶段
  复制网关、默认配置与许可证，以 UID 10001 运行
                                      │
                                      ▼
compose.yaml
  gateway:8080 ──► upstream-a:9000 / upstream-b:9000
```

- **多阶段构建**：最终运行镜像不含源码、CMake 和编译器，体积和攻击面更小。
- **非 root 用户**：网关与 mock 上游均使用 UID `10001` 运行。
- **只读根文件系统**：服务只在临时的 `/tmp` 可写，减少意外写入。
- **健康检查与依赖顺序**：网关等待两个上游健康后再启动。
- **优雅停止**：`docker stop` 发送 `SIGTERM`，网关会进入已有的优雅停机流程。

## 7. 公司网络使用代理（可选）

只有 Docker 构建阶段无法下载 apt 依赖时才需要代理。不要把代理地址写进 `Dockerfile` 或提交到 Git。一次性传入环境变量即可：

```bash
docker compose build \
  --build-arg HTTP_PROXY="$HTTP_PROXY" \
  --build-arg HTTPS_PROXY="$HTTPS_PROXY" \
  --build-arg NO_PROXY="$NO_PROXY"
```

这些参数只用于 build 阶段，不会写入最终运行镜像。构建完成后照第 2 节执行 `docker compose up -d`。

## 常用命令速查

```bash
docker compose config              # 校验配置
docker compose up --build -d       # 构建并后台启动
docker compose ps                  # 查看服务状态
docker compose logs -f gateway     # 跟踪网关日志
curl --noproxy '*' --fail http://127.0.0.1:8080/livez
docker compose down                # 停止并删除演示环境
```
