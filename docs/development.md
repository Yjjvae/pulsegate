# 本地开发与验证

以下命令从仓库根目录运行。集成测试需要 Linux 回环套接字。只想运行多上游演示时，可以直接使用 [Docker Compose](docker-quickstart.md)。跨环境开发按[远端独立目录布局](pulsegate-remote-plan.md#remote-layout)及[交接证据规范](pulsegate-remote-plan.md#remote-evidence)保留独立检出、构建和结果；远端模拟上游发布操作见[单机 Compose 发布指南](../deploy/compose/README.md)，不把开发演示作为真实业务发布。

## 构建与测试

Ubuntu 24.04 可使用下列基础工具。其他发行版需提供 CMake 3.24+、C++20 编译器和 Boost 1.83+。首次配置会获取 [yaml-cpp、spdlog、prometheus-cpp 和测试依赖](dependencies.md)。

```bash
sudo apt-get update
sudo apt-get install -y build-essential cmake ninja-build libboost-dev git python3 curl
cmake --preset debug
cmake --build --preset debug --parallel 4
ctest --preset debug --output-on-failure --no-tests=error
```

迁移检出目录后，核对 `build/debug/CMakeCache.txt` 中的 `CMAKE_HOME_DIRECTORY`。路径失效时另建构建目录，避免覆盖历史实验使用的二进制。定位失败时可用 `ctest --preset debug -N` 查测试名，再用 `-R` 缩小范围。

```bash
ctest --preset debug -R 'ConfigCliTest|UpstreamPoolTest|AsyncHttpServerTest' --output-on-failure --no-tests=error
```

## 本地联调

[本地配置](../config/pulsegate.example.yaml)监听回环地址的 8080 端口，使用 4 个 I/O worker。若已启动默认 Compose，请先停止它或选用不同的监听端口。以下三个进程分别在独立终端运行。先确保两个上游已监听，再启动网关。

**终端一**运行支持连接复用的上游。

```bash
python3 tools/mock_upstream.py --port 9001 --name upstream-a --keep-alive
```

**终端二**运行发送分块响应的上游。

```bash
python3 tools/mock_upstream.py --port 9002 --name upstream-b --chunked
```

**终端三**检查配置并启动网关。

```bash
./build/debug/app/pulsegate --check-config config/pulsegate.example.yaml
./build/debug/app/pulsegate --config config/pulsegate.example.yaml
```

在另一个终端发请求，观察网关日志的 `request_id`、`upstream` 和 `outcome`。

```bash
curl --noproxy '*' --fail http://127.0.0.1:8080/readyz
curl --noproxy '*' --include http://127.0.0.1:8080/proxy/orders
curl --noproxy '*' --include http://127.0.0.1:8080/proxy/orders
curl --noproxy '*' --fail --data-binary 'hello' http://127.0.0.1:8080/echo
curl --noproxy '*' --fail http://127.0.0.1:8080/metrics
```

两个健康上游应轮流返回 `hello from mock upstream`。检查响应头的 `X-Request-Id` 与访问日志是否对应。`/echo` 直接返回 `hello`，不访问上游。结束时先用 Ctrl+C 停止网关，再停止两个上游。连接复用和强制取消的验证见[网关运行行为](gateway.md)。

## 可选构建

不同选项使用独立构建目录，避免改变日常 Debug 缓存。

### Redis 共享配额

启用测试时还需安装 `redis-server`，CTest 会在回环地址启动临时实例。可以用 `-DREDIS_SERVER=/path/to/redis-server` 指定程序路径。默认关闭 Redis 的构建会拒绝显式启用共享限流的配置。

```bash
cmake --preset debug -B build/redis-debug -DPULSEGATE_ENABLE_REDIS=ON
cmake --build build/redis-debug --parallel 4
ctest --test-dir build/redis-debug --output-on-failure --no-tests=error
./build/redis-debug/app/pulsegate --check-config config/pulsegate.redis.yaml
```

配置检查不访问 Redis。实际使用容器服务名的双网关环境按[实验步骤](benchmarks/p5-redis-quota.md)启动。

### 同步服务器与静态文件示例

```bash
cmake --preset debug -B build/examples -DPULSEGATE_BUILD_EXAMPLES=ON
cmake --build build/examples --parallel 4 --target pulsegate_sync_baseline pulsegate_example_tests
ctest --test-dir build/examples -L examples --no-tests=error --output-on-failure
./build/examples/examples/pulsegate_sync_baseline --listen 127.0.0.1:8080
```

同步示例一次处理一条连接，访问 `/health` 可得到 `hello world`。开启示例不会给主程序添加静态路由。

### Release 与性能复测

```bash
cmake --preset release
cmake --build --preset release --target pulsegate --parallel 4
export PULSEGATE_BIN="$PWD/build/release/app/pulsegate"
python3 tools/reproduce_proxy.py
```

诊断脚本输出观察值，退出码为零仍需核对各次状态、正文和业务建连。正式复测请使用[压测方法](../benchmarks/README.md)和新的结果目录。

## CI 如何选择检查

[工作流](../.github/workflows/ci.yml)按实际文件路径分流。PR 比较与目标分支共同祖先以来的全部修改，推送到 `main` 时比较推送前后的提交。提交标题中的 `docs:` 不影响判定。

- 只有根目录或 `docs/` 下的 `.md` 文件，以及 `benchmarks/README.md`、`tests/fuzz/README.md`、`.github/pull_request_template.md`、`deploy/compose/README.md` 和 `deploy/monitoring/README.md` 进入轻量检查。运行分类脚本测试和 `git diff --check`，检查新增空白错误和冲突标记。链接与命令内容仍需审查。
- 其余改动沿用常规构建、测试、静态分析和 Docker 冒烟，包括 `deploy/` 下其他路径（配置、脚本或非白名单 Markdown）；不能只看文件扩展名或提交标题判定轻量检查。重命名同时检查新旧路径。空差异或 Git 无法比较提交时也运行常规检查。
- 定时和手动触发始终运行完整检查，包括 TSan。本地可运行 `bash .github/scripts/test-ci-scope.sh` 验证分类规则。
- 按实际变更记录本地及 CI 验证：轻量文档检查仍审阅链接、事实和命令，不能报告未执行的构建或测试；已提交的 PR 内容还应按共同祖先以来的差异检查（工作树或暂存区的未提交内容另检查）。常规构建的 CTest 必须实际发现测试（`--no-tests=error`），报告通过、失败与跳过原因；涉及异步生命周期变更分别跑 ASan/UBSan 和 TSan。最终发布 SHA 另按[发布验收计划](acceptance-plan.md)查完整质量门禁，包括 TSan 实际运行、默认与 Redis 构建和 Compose 正文冒烟，轻量 CI 绿灯不代替发布验收。

## 生命周期与静态检查

涉及异步所有权、取消和跨线程状态时分别运行 ASan/UBSan 和 TSan。

```bash
cmake --preset asan
cmake --build --preset asan --parallel 4
ctest --preset asan --output-on-failure --no-tests=error
cmake --preset tsan
cmake --build --preset tsan --parallel 4
ctest --preset tsan --output-on-failure --no-tests=error
```

[CI](../.github/workflows/ci.yml) 的 GCC Debug 关闭示例和 Redis，Clang Debug 与两套 Sanitizer 启用它们。复现这些任务时在相应预设的配置命令中加上 `-DPULSEGATE_BUILD_EXAMPLES=ON -DPULSEGATE_ENABLE_REDIS=ON -DPULSEGATE_WARNINGS_AS_ERRORS=ON`。TSan 在定时或手动触发时运行。

格式和静态检查需要 clang-format、Clang 和 clang-tidy。下面的静态分析启用全部可选组件，需提供 redis-server。

```bash
git ls-files -z -- '*.cpp' '*.h' | xargs -0 -r clang-format --dry-run --Werror
cmake --preset clang-tidy -DPULSEGATE_BUILD_EXAMPLES=ON -DPULSEGATE_ENABLE_REDIS=ON
git ls-files -z -- 'app/*.cpp' 'src/*.cpp' 'tests/*.cpp' 'examples/*.cpp' | \
  xargs -0 -r -n 1 -P 2 clang-tidy -p build/clang-tidy --quiet
```

排查异步调度时可配置并构建 `asio-tracking` 预设，使用 `build/asio-tracking/app/pulsegate` 启动诊断实例。请求解析器的语料、运行参数和最小化流程见 [Fuzz 指南](../tests/fuzz/README.md)。
