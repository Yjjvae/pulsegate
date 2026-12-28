#include "pulsegate/http/config.h"

#include <gtest/gtest.h>

#include <algorithm>
#include <boost/asio/executor_work_guard.hpp>
#include <boost/asio/io_context.hpp>
#include <chrono>
#include <filesystem>
#include <fstream>
#include <future>
#include <string>
#include <thread>

namespace pulsegate::http {
namespace {

class ConfigFile {
   public:
    explicit ConfigFile(std::string contents)
        : path_(std::filesystem::temp_directory_path() /
                ("pulsegate-config-" +
                 std::to_string(std::chrono::steady_clock::now().time_since_epoch().count()) +
                 ".yaml")) {
        write(std::move(contents));
    }
    ~ConfigFile() {
        std::error_code error;
        std::filesystem::remove(path_, error);
    }
    void write(std::string contents) const {
        std::ofstream output(path_);
        if (!output.is_open()) throw std::runtime_error("cannot write test configuration");
        output << contents;
        if (!output.good()) throw std::runtime_error("cannot flush test configuration");
    }
    [[nodiscard]] const std::filesystem::path& path() const noexcept {
        return path_;
    }

   private:
    std::filesystem::path path_;
};

constexpr std::string_view kValidConfig = R"yaml(
server:
  listen_host: 127.0.0.1
  listen_port: 8080
  io_threads: 2
  max_connections: 32
  max_header_bytes: 16384
  max_body_bytes: 1048576
global_rate_limit: {requests_per_second: 200, burst: 40, per_client: true}
upstreams:
  - name: catalog
    endpoints: [127.0.0.1:9001, 127.0.0.1:9002]
    connect_timeout_ms: 300
    response_timeout_ms: 2000
    downstream_write_timeout_ms: 345
    max_connections_per_endpoint: 4
routes:
  - path_prefix: /api/
    upstream: catalog
    rate_limit:
      requests_per_second: 100
      burst: 20
      per_client: true
logging:
  level: info
  format: json
)yaml";

TEST(ConfigLoaderTest, PoolCapacityKeepsDefaultAndValidatesExplicitIdleLimit) {
    ConfigLoader loader;
    ConfigFile file{std::string(kValidConfig)};
    EXPECT_EQ(
        loader.loadFromFile(file.path()).upstreams[0].proxy_limits.pool_limits.max_idle_connections,
        4U);
    auto large = std::string(kValidConfig);
    const auto capacity = large.find("max_connections_per_endpoint: 4");
    large.replace(capacity, std::string("max_connections_per_endpoint: 4").size(),
                  "max_connections_per_endpoint: 64");
    file.write(large);
    EXPECT_EQ(
        loader.loadFromFile(file.path()).upstreams[0].proxy_limits.pool_limits.max_idle_connections,
        8U);
    for (const auto value :
         {"1", "64", "0", "-1", "65", "1.5", "nope", "99999999999999999999999999"}) {
        SCOPED_TRACE(value);
        auto candidate = large;
        candidate.insert(candidate.find("\nroutes:"),
                         "\n    max_idle_connections_per_endpoint: " + std::string(value));
        file.write(candidate);
        if (std::string_view(value) == "1" || std::string_view(value) == "64") {
            const auto loaded = loader.loadFromFile(file.path());
            EXPECT_EQ(loaded.upstreams[0].proxy_limits.pool_limits.max_idle_connections,
                      std::stoul(value));
        } else {
            EXPECT_THROW((void)loader.loadFromFile(file.path()), ConfigValidationError);
        }
    }
}

TEST(ConfigLoaderTest, RejectsUnsupportedSharedLimitAndReportsPolicyErrors) {
    ConfigFile file{R"yaml(
upstreams:
  - {name: catalog, endpoints: ["localhost:9001"]}
routes:
  - path_prefix: /api/
    upstream: catalog
    shared_rate_limit: {enabled: true, requests_per_second: 10, burst: 3}
  - path_prefix: /other/
    upstream: catalog
    shared_rate_limit: {requests_per_second: 0, burst: 0, timeout_ms: 0, failure_policy: ignore}
)yaml"};
    try {
        (void)ConfigLoader{}.loadFromFile(file.path());
        FAIL() << "shared limits silently ignored";
    } catch (const ConfigValidationError& error) {
        const std::string message = error.what();
        EXPECT_NE(message.find("routes[0].shared_rate_limit.enabled"), std::string::npos);
        for (const auto field : {"requests_per_second", "burst", "timeout_ms", "failure_policy"}) {
            EXPECT_NE(message.find(std::string("routes[1].shared_rate_limit.") + field),
                      std::string::npos);
        }
    }
}

TEST(ConfigLoaderTest, RejectsRemovedRouteCacheEvenWhenDisabled) {
    ConfigFile file{R"yaml(
upstreams:
  - {name: catalog, endpoints: ["localhost:9001"]}
routes:
  - {path_prefix: /api/, upstream: catalog, cache: {enabled: true}}
  - {path_prefix: /other/, upstream: catalog, cache: {enabled: false}}
  - {path_prefix: /empty/, upstream: catalog, cache: null}
)yaml"};
    try {
        (void)ConfigLoader{}.loadFromFile(file.path());
        FAIL() << "obsolete cache settings were accepted";
    } catch (const ConfigValidationError& error) {
        const std::string message = error.what();
        for (const auto path : {"routes[0].cache", "routes[1].cache", "routes[2].cache"})
            EXPECT_NE(message.find(path), std::string::npos) << message;
        EXPECT_NE(message.find("remove"), std::string::npos);
    }
}

TEST(ConfigLoaderTest, RejectsRemovedFieldsWithMigrationPaths) {
    ConfigFile file{R"yaml(
server: {output_high_water_bytes: 4096, output_low_water_bytes: 2048}
upstreams:
  - {name: catalog, endpoints: ["localhost:9001"], pool_shards: 1}
)yaml"};
    try {
        (void)ConfigLoader{}.loadFromFile(file.path());
        FAIL() << "obsolete settings were accepted";
    } catch (const ConfigValidationError& error) {
        const std::string message = error.what();
        for (const auto path : {"server.output_high_water_bytes", "server.output_low_water_bytes",
                                "upstreams[0].pool_shards"}) {
            EXPECT_NE(message.find(path), std::string::npos);
        }
        EXPECT_NE(message.find("remove"), std::string::npos);
    }
}

TEST(ConfigLoaderTest, RejectsInvalidLimitsBeforeRuntimeAssembly) {
    ConfigFile file{R"yaml(
server: {listen_host: bad-address, max_header_bytes: 65537, max_body_bytes: 16777217}
global_rate_limit: {requests_per_second: .nan, burst: 0, per_client: nope}
upstreams:
  - name: demo
    endpoints: ["demo:65536"]
    response_timeout_ms: 0
    downstream_write_timeout_ms: 0
    max_connections_per_endpoint: 0
routes:
  - path_prefix: /proxy/
    upstream: demo
    rate_limit: {requests_per_second: .inf, burst: 1, per_client: bad}
)yaml"};
    try {
        (void)ConfigLoader{}.loadFromFile(file.path());
        FAIL() << "invalid configuration passed preflight";
    } catch (const ConfigValidationError& error) {
        const std::string message = error.what();
        for (const auto path :
             {"server.listen_host", "server.max_header_bytes", "server.max_body_bytes",
              "global_rate_limit.requests_per_second", "global_rate_limit.burst",
              "global_rate_limit.per_client", "upstreams[0].endpoints[0]",
              "upstreams[0].response_timeout_ms", "upstreams[0].downstream_write_timeout_ms",
              "upstreams[0].max_connections_per_endpoint",
              "routes[0].rate_limit.requests_per_second", "routes[0].rate_limit.per_client"}) {
            EXPECT_NE(message.find(path), std::string::npos) << path;
        }
    }
}

TEST(ConfigLoaderTest, LoadsTypedYamlAndAppliesDefaults) {
    ConfigFile file{std::string(kValidConfig)};
    const auto config = ConfigLoader{}.loadFromFile(file.path());

    EXPECT_EQ(config.server.listen_host, "127.0.0.1");
    EXPECT_EQ(config.server.listen_port, 8080U);
    EXPECT_EQ(config.server.io_threads, 2U);
    ASSERT_TRUE(config.global_rate_limit);
    EXPECT_TRUE(config.global_rate_limit->per_client);
    EXPECT_EQ(config.global_rate_limit->requests_per_second, 200.0);
    ASSERT_EQ(config.upstreams.size(), 1U);
    EXPECT_EQ(config.upstreams.front().endpoints.size(), 2U);
    EXPECT_FALSE(config.upstreams.front().proxy_limits.public_authority);
    EXPECT_EQ(config.upstreams.front().proxy_limits.downstream_write_timeout,
              std::chrono::milliseconds(345));
    ASSERT_EQ(config.routes.size(), 1U);
    ASSERT_TRUE(config.routes.front().rate_limit);
    EXPECT_TRUE(config.routes.front().rate_limit->per_client);
    EXPECT_EQ(config.routes.front().rate_limit->burst, 20.0);
    EXPECT_EQ(config.logging.format, "json");
}

TEST(ConfigLoaderTest, LoadsAndCanonicalizesPublicAuthorityOptIn) {
    auto yaml = std::string(kValidConfig);
    yaml.insert(yaml.find("    connect_timeout_ms:"),
                "    public_authority: \"Gateway.TEST:80\"\n");
    ConfigFile file{std::move(yaml)};
    const auto config = ConfigLoader{}.loadFromFile(file.path());
    const auto& authority = config.upstreams.at(0).proxy_limits.public_authority;
    ASSERT_TRUE(authority);
    EXPECT_EQ(*authority, "gateway.test");
}

TEST(ConfigLoaderTest, RejectsInvalidPublicAuthorityConfiguration) {
    for (const auto value : {"null", "[]", R"("")", R"("http://gateway.test")",
                             R"("gateway.test:65536")", R"("gateway.test,evil.test")"}) {
        auto yaml = std::string(kValidConfig);
        yaml.insert(yaml.find("    connect_timeout_ms:"),
                    std::string("    public_authority: ") + value + "\n");
        ConfigFile file{std::move(yaml)};
        EXPECT_THROW((void)ConfigLoader{}.loadFromFile(file.path()), ConfigValidationError);
    }
}

TEST(ConfigLoaderTest, ReturnsAllMeaningfulValidationErrors) {
    Config config;
    config.server.listen_port = 70000;
    config.server.io_threads = 0;
    config.global_rate_limit = RateLimitConfig{};
    config.upstreams.push_back({.name = "orders", .endpoints = {{.host = "", .service = ""}}});
    config.routes.push_back({.path_prefix = "relative", .upstream = "missing", .rate_limit = {}});

    const auto errors = ConfigLoader{}.validate(config);
    std::vector<std::string> paths;
    for (const auto& error : errors) paths.push_back(error.path);
    EXPECT_NE(std::find(paths.begin(), paths.end(), "server.listen_port"), paths.end());
    EXPECT_NE(std::find(paths.begin(), paths.end(), "server.io_threads"), paths.end());
    EXPECT_NE(std::find(paths.begin(), paths.end(), "global_rate_limit.burst"), paths.end());
    EXPECT_NE(std::find(paths.begin(), paths.end(), "routes[0].upstream"), paths.end());
    EXPECT_NE(std::find(paths.begin(), paths.end(), "routes[0].path_prefix"), paths.end());
}

TEST(ConfigManagerTest, WaitsForRuntimePoolAcknowledgementBeforePublishing) {
    ConfigFile file{std::string(kValidConfig)};
    ConfigLoader loader;
    auto initial = std::make_shared<const ConfigSnapshot>(
        ConfigSnapshot{.value = loader.loadFromFile(file.path()),
                       .source_path = file.path(),
                       .loaded_at = std::chrono::system_clock::now()});
    boost::asio::io_context context;
    auto guard = boost::asio::make_work_guard(context);
    auto manager = std::make_shared<ConfigManager>(context.get_executor(), file.path(), initial);
    std::jthread runner([&context] { context.run(); });
    auto changed = std::string(kValidConfig);
    changed.replace(changed.find("max_connections_per_endpoint: 4"),
                    std::string("max_connections_per_endpoint: 4").size(),
                    "max_connections_per_endpoint: 12\n    max_idle_connections_per_endpoint: 10");
    file.write(changed);
    std::promise<ConfigReloadResult> result;
    auto future = result.get_future();
    std::promise<std::function<void()>> pending;
    manager->requestReload(
        [&](ConfigReloadResult value) { result.set_value(std::move(value)); },
        [&](const Config& before, const Config& after, std::function<void()> done) {
            EXPECT_EQ(before.upstreams[0].proxy_limits.pool_limits.max_connections, 4U);
            EXPECT_EQ(after.upstreams[0].proxy_limits.pool_limits.max_connections, 12U);
            EXPECT_EQ(after.upstreams[0].proxy_limits.pool_limits.max_idle_connections, 10U);
            pending.set_value(std::move(done));
        });
    auto done = pending.get_future().get();
    EXPECT_EQ(manager->snapshot(), initial);
    EXPECT_EQ(future.wait_for(std::chrono::milliseconds(0)), std::future_status::timeout);
    std::promise<ConfigReloadResult> concurrent;
    manager->requestReload(
        [&](ConfigReloadResult value) { concurrent.set_value(std::move(value)); });
    EXPECT_FALSE(concurrent.get_future().get().published);
    done();
    EXPECT_TRUE(future.get().published);
    EXPECT_EQ(manager->snapshot()->value.upstreams[0].proxy_limits.pool_limits.max_idle_connections,
              10U);

    changed.replace(changed.find("max_idle_connections_per_endpoint: 10"),
                    std::string("max_idle_connections_per_endpoint: 10").size(),
                    "max_idle_connections_per_endpoint: 13");
    file.write(changed);
    std::promise<ConfigReloadResult> invalid;
    manager->requestReload([&](ConfigReloadResult value) { invalid.set_value(std::move(value)); },
                           [](const Config&, const Config&, std::function<void()> applied) {
                               ADD_FAILURE() << "invalid candidate reached runtime";
                               applied();
                           });
    EXPECT_FALSE(invalid.get_future().get().published);
    EXPECT_EQ(manager->snapshot()->value.upstreams[0].proxy_limits.pool_limits.max_idle_connections,
              10U);
    changed.replace(changed.find("max_idle_connections_per_endpoint: 13"),
                    std::string("max_idle_connections_per_endpoint: 13").size(),
                    "max_idle_connections_per_endpoint: 8");
    changed.replace(changed.find("listen_port: 8080"), std::string("listen_port: 8080").size(),
                    "listen_port: 8081");
    file.write(changed);
    std::promise<ConfigReloadResult> mixed;
    manager->requestReload([&](ConfigReloadResult value) { mixed.set_value(std::move(value)); },
                           [](const Config&, const Config&, std::function<void()> applied) {
                               ADD_FAILURE() << "static candidate reached runtime";
                               applied();
                           });
    const auto mixed_result = mixed.get_future().get();
    EXPECT_FALSE(mixed_result.published);
    EXPECT_EQ(mixed_result.restart_required, std::vector<std::string>{"server.listen_port"});
    EXPECT_EQ(manager->snapshot()->value.upstreams[0].proxy_limits.pool_limits.max_idle_connections,
              10U);
    manager.reset();
    guard.reset();
    runner.join();
}

TEST(ConfigManagerTest, PublishesDynamicChangeButKeepsSnapshotOnStaticChange) {
    ConfigFile file{std::string(kValidConfig)};
    ConfigLoader loader;
    auto initial = std::make_shared<const ConfigSnapshot>(
        ConfigSnapshot{.value = loader.loadFromFile(file.path()),
                       .source_path = file.path(),
                       .loaded_at = std::chrono::system_clock::now()});
    boost::asio::io_context context;
    auto guard = boost::asio::make_work_guard(context);
    auto manager = std::make_shared<ConfigManager>(context.get_executor(), file.path(), initial);
    std::jthread runner([&context] { context.run(); });

    file.write(std::string(kValidConfig)
                   .replace(std::string(kValidConfig).find("level: info"), 11, "level: debug"));
    std::promise<ConfigReloadResult> first;
    manager->requestReload(
        [&first](ConfigReloadResult result) { first.set_value(std::move(result)); });
    const auto first_result = first.get_future().get();
    EXPECT_TRUE(first_result.published);
    EXPECT_EQ(manager->snapshot()->value.logging.level, "debug");

    file.write(
        std::string(kValidConfig)
            .replace(std::string(kValidConfig).find("listen_port: 8080"), 17, "listen_port: 8081"));
    std::promise<ConfigReloadResult> second;
    manager->requestReload(
        [&second](ConfigReloadResult result) { second.set_value(std::move(result)); });
    const auto second_result = second.get_future().get();
    EXPECT_FALSE(second_result.published);
    EXPECT_EQ(second_result.restart_required, std::vector<std::string>{"server.listen_port"});
    EXPECT_EQ(manager->snapshot()->value.server.listen_port, 8080U);
    auto changed = std::string(kValidConfig);
    changed.replace(changed.find("per_client: true"), 16, "per_client: false");
    file.write(changed);
    std::promise<ConfigReloadResult> third;
    manager->requestReload(
        [&third](ConfigReloadResult result) { third.set_value(std::move(result)); });
    const auto third_result = third.get_future().get();
    EXPECT_FALSE(third_result.published);
    EXPECT_EQ(third_result.restart_required, std::vector<std::string>{"global_rate_limit"});
    EXPECT_TRUE(manager->snapshot()->value.global_rate_limit->per_client);
    EXPECT_EQ(manager->snapshot()->value.logging.level, "debug");
    changed = std::string(kValidConfig);
    changed.insert(changed.find("    rate_limit:"),
                   "    shared_rate_limit: {enabled: false, timeout_ms: 75}\n");
    file.write(changed);
    std::promise<ConfigReloadResult> fourth;
    manager->requestReload(
        [&fourth](ConfigReloadResult result) { fourth.set_value(std::move(result)); });
    const auto fourth_result = fourth.get_future().get();
    EXPECT_FALSE(fourth_result.published);
    EXPECT_EQ(fourth_result.restart_required, std::vector<std::string>{"routes[0]"});
    changed = std::string(kValidConfig);
    changed.insert(changed.find("    connect_timeout_ms:"),
                   "    public_authority: gateway.test:3000\n");
    file.write(changed);
    std::promise<ConfigReloadResult> fifth;
    manager->requestReload(
        [&fifth](ConfigReloadResult result) { fifth.set_value(std::move(result)); });
    const auto fifth_result = fifth.get_future().get();
    EXPECT_FALSE(fifth_result.published);
    EXPECT_EQ(fifth_result.restart_required, std::vector<std::string>{"upstreams[0]"});
    EXPECT_FALSE(manager->snapshot()->value.upstreams.front().proxy_limits.public_authority);
    manager.reset();
    guard.reset();
    runner.join();
}

}  // namespace
}  // namespace pulsegate::http
