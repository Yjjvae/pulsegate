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
    unit/router_test.cpp
    unit/reverse_proxy_test.cpp
  unit/upstream_health_test.cpp
  unit/health_checker_test.cpp
  unit/upstream_pool_test.cpp
    unit/deadline_test.cpp
    unit/asio_runtime_test.cpp
    unit/listener_test.cpp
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

find_program(OPENSSL_CLI openssl REQUIRED)
add_test(
  NAME HttpsCliTest
  COMMAND "${Python3_EXECUTABLE}" "${CMAKE_CURRENT_SOURCE_DIR}/integration/https_cli_test.py"
          "$<TARGET_FILE:pulsegate>" "${OPENSSL_CLI}"
)
set_tests_properties(HttpsCliTest PROPERTIES TIMEOUT 60)

# Check the generated target graph even in incremental builds with stale binaries.
foreach(target IN ITEMS pulsegate_sync_server pulsegate_sync_baseline pulsegate_static_files pulsegate_example_tests)
  if(PULSEGATE_BUILD_EXAMPLES AND NOT TARGET ${target})
    message(SEND_ERROR "Missing optional example target: ${target}")
  elseif(NOT PULSEGATE_BUILD_EXAMPLES AND TARGET ${target})
    message(SEND_ERROR "Unexpected example target in default build: ${target}")
  endif()
endforeach()

foreach(target IN ITEMS pulsegate_net pulsegate_http pulsegate_unit_tests)
  get_target_property(sources ${target} SOURCES)
  foreach(source IN LISTS sources)
    if(source MATCHES "(^|/)(sync_http_server|file_service|static_file_handler)(_test)?[.]cpp$")
      message(SEND_ERROR "${target} still compiles example source: ${source}")
    endif()
  endforeach()
endforeach()

# Hold real Asio resolver workers in getaddrinfo without relying on external DNS.
if(CMAKE_SYSTEM_NAME STREQUAL "Linux")
  add_executable(pulsegate_dns_tests integration/dns_deadline_test.cpp)
  target_link_libraries(pulsegate_dns_tests PRIVATE PulseGate::http GTest::gtest_main)
  target_link_options(pulsegate_dns_tests PRIVATE "LINKER:--wrap=getaddrinfo")
  gtest_discover_tests(pulsegate_dns_tests DISCOVERY_MODE PRE_TEST PROPERTIES TIMEOUT 15)
endif()

if(PULSEGATE_ENABLE_REDIS)
  find_program(REDIS_SERVER redis-server REQUIRED)
  add_test(NAME RedisQuotaTest COMMAND "${Python3_EXECUTABLE}"
    "${CMAKE_CURRENT_SOURCE_DIR}/integration/redis_quota_test.py"
    "$<TARGET_FILE:pulsegate>" "${REDIS_SERVER}")
  set_tests_properties(RedisQuotaTest PROPERTIES TIMEOUT 40)
endif()
