add_library(pulsegate_sync_server STATIC src/net/sync_http_server.cpp)
target_include_directories(pulsegate_sync_server PUBLIC "${CMAKE_CURRENT_SOURCE_DIR}/include")
target_link_libraries(pulsegate_sync_server PUBLIC PulseGate::net)

add_executable(pulsegate_sync_baseline app/pulsegate_sync_main.cpp)
target_link_libraries(pulsegate_sync_baseline PRIVATE pulsegate_sync_server)

add_library(pulsegate_static_files STATIC
  src/http/file_service.cpp
  src/http/static_file_handler.cpp
)
target_include_directories(pulsegate_static_files PUBLIC "${CMAKE_CURRENT_SOURCE_DIR}/include")
target_link_libraries(pulsegate_static_files PUBLIC PulseGate::http)

if(PULSEGATE_BUILD_TESTS)
  include(GoogleTest)
  add_executable(pulsegate_example_tests
    tests/integration/sync_http_server_test.cpp
    tests/unit/static_file_handler_test.cpp
  )
  target_link_libraries(pulsegate_example_tests PRIVATE
    pulsegate_sync_server pulsegate_static_files GTest::gtest_main
  )
  gtest_discover_tests(pulsegate_example_tests DISCOVERY_MODE PRE_TEST PROPERTIES LABELS examples)
endif()
