# P7.1 Kubernetes 双副本部署示例

本例复用现有网关 runtime 镜像、`/livez`、`/readyz`、SIGTERM 和优雅停机。仅面向**隔离测试集群**、Redis OFF 和合成上游；保留原 Compose 入口。不部署公开入口、生产 Redis、HPA、服务网格、动态控制面，也不将单节点双副本视为跨机器扩展证据。

## 准备和部署

使用独立测试 context 和独占 namespace，确认资源足以同时调度三个网关 Pod（滚动过程包含一个 surge）及 mock。默认每网关 1 worker、250m/64Mi requests、1 CPU/256Mi limits，仅是生命周期验证配置，不是容量建议。

示例使用本地镜像标签和 `imagePullPolicy: Never`，故必须将**同一准确版本**镜像加载到所有测试节点。Dockerfile 最后一个 stage 是 mock，必须显式区分 build target。下面仅适用于尚未使用这些示例标签的本地 kind 测试集群，从干净候选源码根目录执行。

```bash
set -euo pipefail
: "${KIND_TEST_CLUSTER:?Set the isolated kind cluster name}"
: "${KUBE_CONTEXT:?Set the isolated test context}"
test "$KUBE_CONTEXT" = "kind-$KIND_TEST_CLUSTER"
test -z "$(git status --short)"
sha=$(git rev-parse HEAD)
gateway_image=pulsegate-gateway:p7-demo-v1
mock_image=pulsegate-mock:p7-demo-v1
# 禁止覆盖已有标签。再次演练应选新标签并更新独立 release 文件副本。
if docker image inspect "$gateway_image" >/dev/null 2>&1 ||
   docker image inspect "$mock_image" >/dev/null 2>&1; then
  echo "Choose unused version-specific image tags" >&2
  exit 1
fi
docker build --target runtime --build-arg PULSEGATE_ENABLE_REDIS=OFF -t "$gateway_image" .
docker build --target mock-upstream -t "$mock_image" .
docker image inspect --format '{{.Id}} {{join .RepoDigests " "}}' "$gateway_image" "$mock_image"
printf 'source=%s\n' "$sha"
kind load docker-image --name "$KIND_TEST_CLUSTER" "$gateway_image" "$mock_image"
```

`KIND_TEST_CLUSTER` 必须是已建立的专用测试集群名称。使用其他 Kubernetes 环境时，按其镜像分发方式导入。真实分发请选择来源已验证的镜像摘要（`registry/repository@sha256:...`）与合适的拉取策略，不直接使用本地演示标签。一个镜像标签不得被覆盖来冒充新版本。

使用实际运行镜像预检内嵌 YAML，不启动服务、不联系上游。离线清单结构检查可以独立执行：

```bash
set -euo pipefail
python3 -B deploy/kubernetes/test_manifests.py -v
python3 -c 'import yaml; print(yaml.safe_load(open("deploy/kubernetes/configmap.yaml"))["data"]["config.yaml"], end="")' |
  docker run --rm -i --network none "$gateway_image" --check-config /dev/stdin
```

接下来显式指定已核对的空测试 namespace（不要使用默认或生产 context）。此处的 `KUBE_CONTEXT` 和 `TEST_NS` 由操作者设置；没有设定则停止。以下命令需 Bash，所有 Kubernetes 操作限定 context/namespace。

```bash
set -euo pipefail
: "${KUBE_CONTEXT:?Set the isolated test context}"
: "${TEST_NS:?Set an unused test namespace}"
k() { kubectl --context "$KUBE_CONTEXT" --namespace "$TEST_NS" "$@"; }
# 必须新建成功，不接管已存在的 namespace。
kubectl --context "$KUBE_CONTEXT" create namespace "$TEST_NS" || exit 1

k apply --dry-run=server -f deploy/kubernetes/
k apply -f deploy/kubernetes/mock-upstream.yaml
k rollout status deployment/mock-upstream --timeout=120s
k apply -f deploy/kubernetes/configmap.yaml -f deploy/kubernetes/service.yaml -f deploy/kubernetes/deployment.yaml
k rollout status deployment/pulsegate --timeout=120s
k get pods -l app.kubernetes.io/name=pulsegate -o wide
k get endpointslice -l kubernetes.io/service-name=pulsegate
k get pods -l app.kubernetes.io/name=pulsegate -o jsonpath='{range .items[*]}{.metadata.name}{" "}{.metadata.uid}{" "}{.status.containerStatuses[0].imageID}{" "}{.spec.volumes[0].configMap.name}{"\n"}{end}'
```

`--check-config` 只证明配置解析合法，不证明镜像、网络和上游可用；Pod Running 或 rollout status 成功也不是业务验收。通过隔离集群内客户端逐个请求两个网关 Pod 的 IP 及 `pulsegate:8080` Service 的 `/api/hello`，每次必须收到完整 HTTP 200 与精确正文 `hello from mock upstream\n`。检查 mock 的独立可达性。仅临时人工检查可对 Service 使用回环 `kubectl port-forward --address 127.0.0.1 service/pulsegate 18080:8080`；port-forward 会绑定一个选中 Pod，**不是**实际 Service 负载均衡路径，不用来判定多副本切换。不得开放公网端口。

## 可选 HTTPS

需要 TLS 终止时使用 [HTTPS 变体](../../docs/https.md#container-deployment)。它不修改默认明文示例，复用原 Deployment 与 Service，并在独立的部署副本中切换证书、配置和三种探针。不要将协议不同的 Pod 混入一个 Service，也不要把本地演示标签用于正式镜像分发。

## 滚动更新和回退

- 保存每版明确的源码 SHA、实际镜像 ID/摘要、配置内容 SHA、ConfigMap 名称和 Deployment revision。保留前一已验证配对镜像和配置对象。
- 每次配置变化在独立 release 文件副本中创建一个**新名字**的 immutable ConfigMap（如 `pulsegate-config-v2`），不改、不删再重建旧名；更新 Deployment 的 Pod template 引用和候选镜像。先用候选实际镜像运行 `--check-config`，然后 apply 新 ConfigMap，最后才 apply 新 Deployment。不要用 `--prune` 删除旧配置。
- 默认策略 `maxUnavailable: 0`、`maxSurge: 1`。记录新旧 Pod UID、实际 imageID、ConfigMap 引用与 readiness。若超出 progress deadline，不将卡住的 rollout 当作成功；查明原因，不扩大资源或改变安全策略掩盖失败。

更新失败后，在旧版本资源仍存在的前提下，按已记录的明确 revision 回退，而非假定上一个 revision 必然健康：

```bash
set -euo pipefail
: "${KNOWN_GOOD_REVISION:?Set the verified revision number}"
[[ "$KNOWN_GOOD_REVISION" =~ ^[1-9][0-9]*$ ]] || exit 1
k rollout history deployment/pulsegate
k rollout undo deployment/pulsegate --to-revision="$KNOWN_GOOD_REVISION"
k rollout status deployment/pulsegate --timeout=120s
```

回读两个 Pod 的实际 imageID 和 ConfigMap 引用、配置摘要和正文；只换配置、镜像相同的测试不证明跨镜像版本回退。Deployment history 不保存镜像本体或独立 ConfigMap；缺少旧对象/镜像即无法可靠回退。不要在回退窗口内清理。正常发布遇到预检错误应在 apply 前停止；隔离验收可刻意绕过预检创建另一份错误配置，验证新 Pod 不就绪、旧 Pod 保持业务及真实回退，绝不能在生产环境注入错误配置。

## 优雅退出和 P7.1 验收

PulseGate 的 `/readyz` 判断服务器是否进入 drain，`/livez` 是本地进程状态而非上游健康。TERM 会同时进入 drain、停止 accept、处理已进入业务/写响应的请求，并在 15 秒应用期限后强制关闭剩余会话。新的探针连接届时可能无法建立，而不一定收到 HTTP 503。已有连接上尚未接收完整的请求也不保证完成。

Kubernetes 将 terminating EndpointSlice endpoint 标为 not ready，端点传播和 kubelet 停机是异步的。这里用 5 秒有界 preStop delay 给传播留出时间，再发 TERM；30 秒 termination grace 包括该 5 秒、15 秒应用 drain 与 10 秒余量。**这不是零中断保证，也不证明实际摘流先于 TERM。** 参见 [Pod termination](https://kubernetes.io/docs/concepts/workloads/pods/pod-termination/)、[immutable ConfigMaps](https://kubernetes.io/docs/concepts/configuration/configmap/#immutable-configmaps) 和 [probes](https://kubernetes.io/docs/concepts/workloads/pods/probes/)。

正式本阶段验证需要在隔离集群保留以下实际结果，而不是只通过清单检查：

1. 两个 Pod 各自与 Service 的健康、精确业务正文和实际镜像/配置。
2. 用独立合成慢事务观察已进入某旧 Pod 上游的请求（显式 started marker，不只按 sleep 猜时序），在该 Pod 正常删除/TERM 期间验证请求仍在途、完整正文结束、旧进程正常退出且没有 SIGKILL、替代 Pod 的 UID 不同。独立记录 EndpointSlice terminating/not ready 变化和新 Service 连接继续服务的实际时间线；必要时观察超期取消但不将截断 200 计作成功。
3. 正常滚动更新期间持续业务请求；实际错误配置造成新 Pod 不就绪后回退至确切上一健康配对。记录版本、两个副本与正文恢复。
4. 使用集群内 Service 客户端的新连接持续发送，禁止自动重试掩盖失败，统计实际分母、HTTP 非成功、正文错误/截断、传输错误、完整延迟、切换时间；不能用重试到成功代替失败率。保存有限脱敏时间线和原始证据至私有目录。

生命周期实验串行，P7.2 跨节点容量和 P7.3 Redis 配额连续性另行验收。完成后仅在确认命名空间确为本次独占、原始证据已保留并获授权时清理本次创建的资源/namespace，不操作其他集群或工作负载。
