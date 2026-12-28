# PulseGate 依赖管理

本项目只保留一种依赖来源策略：**Ubuntu 24.04 系统包提供平台库；项目源码用 CMake FetchContent
拉取固定 revision。** 不同时引入 Conan、vcpkg 或同一库的第二个来源。

## 当前清单

| 组件 | 用途 | 版本/固定值 | 来源 | 许可证 |
| --- | --- | --- | --- | --- |
| Boost.Asio / Boost.System | 异步 I/O、Timer、错误码 | 系统包，最低 1.83 | `libboost-dev` | BSL-1.0 |
| OpenSSL | 下游 TLS 终止、证书与私钥校验 | 系统包，最低 3.0 | 构建 `libssl-dev`、Ubuntu 24.04 运行时 `libssl3t64` | Apache-2.0 |
| Threads | 线程支持 | 操作系统提供 | CMake `Threads::Threads` | 平台组件，不随项目分发 |
| yaml-cpp | YAML 配置解析 | 0.8.0，`f7320141120f720aecc4c32be25586e7da9eb978` | FetchContent Git revision | MIT |
| spdlog（含内置 fmt） | 有界异步访问日志 | 1.16.0，`486b55554f11c9cccc913e11a87085b2a91f706f` | FetchContent archive，SHA-256 校验 | MIT，fmt 含例外条款 |
| prometheus-cpp core | 指标注册、直方图与文本序列化 | 1.3.0，`e5fada43131d251e9c4786b04263ce98b6767ba5` | FetchContent archive，SHA-256 校验 | MIT |
| Python 3 | CTest 命令行回环测试，仅使用标准库 | 系统解释器，网关运行时无需安装 | `python3` | PSF |
| GoogleTest | 单元/集成测试 | 1.17.0，`52eb8108c5bdec04579160ae17225d66034bd723`，SHA-256 已校验 | FetchContent archive | BSD-3-Clause |

spdlog 以静态库私有链接到 HTTP 模块。运行镜像在 `/usr/share/doc/pulsegate/` 保留 spdlog 与 fmt 许可证。升级时复测独立线程池的 `discard_new`、`discard_counter()` 和析构排空顺序，封装依赖 `spdlog::details::thread_pool`。

prometheus-cpp 仅私有静态链接 core，关闭 pull、push、压缩与自带测试。无需 civetweb、curl 或独立监听端口。运行镜像保留 `/usr/share/doc/pulsegate/prometheus-cpp.LICENSE`。升级时复测[指标口径](metrics.md)、桶边界、标签转义及并发抓取。

[HTTPS 入口](https.md)使用 Boost.Asio SSL 和系统 OpenSSL，不自建 TLS 协议栈。回环集成测试用 `openssl` 命令生成临时证书，不保存测试私钥。当前没有使用 Boost.Beast、Conan 或 vcpkg。引入任何一个前，先说明它解决的实际需求，
再通过独立 Pull Request 更新本清单。

## 可复现边界

- Docker runtime/build 使用 `ubuntu:24.04`；GitHub Actions 固定为 `ubuntu-24.04`，两者安装同一发行版的
  `libboost-dev`、`libssl-dev`；
- 本地开发机可使用其他 Linux 发行版，但必须满足 Boost 1.83+；CMake 配置日志会打印实际探测到的版本；
- yaml-cpp 固定 Git commit；spdlog、prometheus-cpp 和 GoogleTest 固定 archive commit 并校验 SHA-256；
- `build/`、FetchContent 生成目录和下载缓存均不会提交；第一次配置需要访问 Ubuntu 软件源和 GitHub，之后可复用
  对应构建目录的缓存；
- 离线构建时不要伪造或替换依赖：保留已配置的构建目录，或在联网机器预先准备依赖缓存。

## 本地验证

```bash
cmake --preset debug
cmake --build --preset debug
ctest --preset debug --output-on-failure --no-tests=error

# 查看本次实际解析到的系统 Boost 和固定源码版本
cmake --preset debug | grep 'PulseGate dependency'
```

第一次从空 `build/` 配置时应看到 Boost、yaml-cpp、spdlog、prometheus-cpp 和 GoogleTest 的版本信息；测试配置不会因为某台机器恰好
安装了系统 GoogleTest 而切换版本。

## 升级流程

一次 Pull Request 只升级一个依赖：

1. 从上游 release/commit 和许可证确认目标版本；
2. 更新 `cmake/Dependencies.cmake` 中的版本、commit 和 archive SHA-256；
3. 更新本清单，并说明兼容性风险；
4. 从干净的独立构建目录运行 Debug、ASan/UBSan、clang-tidy 与 Docker/CI 检查；涉及异步生命周期另做 TSan。按[开发指南](development.md#生命周期与静态检查)及[CI 分流规则](development.md#ci-如何选择检查)记录实际发现的测试数、通过、失败和跳过原因；依赖变更不属于轻量文档检查，正式发布仍需满足[发布验收计划](acceptance-plan.md)的完整质量门禁；
5. 在 PR 中记录旧值、新值、验证结果和回滚方式。

不要直接修改 `build/_deps/`，也不要把第三方源码、二进制、`compile_commands.json` 或下载缓存提交进 Git。

## 未来包管理器迁移

当需要锁定更多二进制依赖、支持多平台或建立公司级缓存时，可以评估 Conan 或 vcpkg。迁移前必须新增 ADR，
说明选择原因、lockfile/registry 策略、许可证/SBOM 流程和从现有 FetchContent 的迁移计划；完成迁移后删除旧来源，
不要让两套依赖解析并存。

## 可选 Redis 共享配额

`PULSEGATE_ENABLE_REDIS` 默认 OFF。开启时沿用 Boost.Asio，专用 RESP2 客户端只发送单键 EVAL 并读取有长度上限的整数回复，无新增链接库。开启测试还需要 PATH 中可用的 `redis-server`，可通过 CMake 的 `REDIS_SERVER` 指定程序路径。测试会启动独立回环实例，不连接已有数据库。CI 使用 Ubuntu 24.04 的系统包。[双网关环境](../compose.redis.yaml)按镜像摘要固定 Redis 7.4 Alpine，服务不打入网关镜像。升级时复测命令超时、取消、时间精度和跨实例原子扣减。
