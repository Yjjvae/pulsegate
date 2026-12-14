add_executable(pulsegate_unit_tests)

target_sources(
  pulsegate_unit_tests
  PRIVATE
    unit/buffer_test.cpp
    unit/circuit_breaker_test.cpp
    unit/config_test.cpp
    unit/http_parser_test.cpp
    unit/http_response_parser_test.cpp
    unit/observability_test.cpp
    unit/rate_limiter_test.cpp
    unit/response_cache_test.cpp
    unit/router_test.cpp
    unit/reverse_proxy_test.cpp
    unit/static_file_handler_test.cpp
  unit/upstream_health_test.cpp
  unit/health_checker_test.cpp
  unit/upstream_pool_test.cpp
    unit/deadline_test.cpp
    unit/asio_runtime_test.cpp
    unit/smoke_test.cpp
)
target_link_libraries(
  pulsegate_unit_tests
  PRIVATE
    PulseGate::core
    PulseGate::http
    PulseGate::runtime
    GTest::gtest_main
)

include(GoogleTest)
gtest_discover_tests(
  pulsegate_unit_tests
  DISCOVERY_MODE PRE_TEST
)

add_executable(pulsegate_integration_tests)

target_sources(
  pulsegate_integration_tests
  PRIVATE
    integration/sync_http_server_test.cpp
)
target_link_libraries(
  pulsegate_integration_tests
  PRIVATE
    PulseGate::net
    GTest::gtest_main
)

gtest_discover_tests(
  pulsegate_integration_tests
  DISCOVERY_MODE PRE_TEST
)

add_executable(pulsegate_async_integration_tests)

target_sources(
  pulsegate_async_integration_tests
  PRIVATE
    integration/async_http_server_test.cpp
)
target_link_libraries(
  pulsegate_async_integration_tests
  PRIVATE
    PulseGate::http
    GTest::gtest_main
)

gtest_discover_tests(
  pulsegate_async_integration_tests
  DISCOVERY_MODE PRE_TEST
)

find_package(Python3 REQUIRED COMPONENTS Interpreter)
add_test(
  NAME ConfigCliTest
  COMMAND "${Python3_EXECUTABLE}" "${CMAKE_CURRENT_SOURCE_DIR}/integration/config_cli_test.py"
          "$<TARGET_FILE:pulsegate>"
)
set_tests_properties(ConfigCliTest PROPERTIES TIMEOUT 30)
