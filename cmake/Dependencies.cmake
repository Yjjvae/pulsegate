include(FetchContent)

find_package(Threads REQUIRED)
find_package(OpenSSL 3.0 REQUIRED COMPONENTS SSL Crypto)

# Boost.System has been header-only since Boost 1.69. Boost 1.89 removed its
# compatibility binary, so requiring the "system" component breaks on valid
# modern installations that intentionally provide no boost_system package.
if(POLICY CMP0167)
  cmake_policy(SET CMP0167 NEW)
endif()
find_package(Boost 1.83 REQUIRED)
message(STATUS "PulseGate dependency: Boost ${Boost_VERSION} from the system package")

# Dependency policy:
# - Boost is supplied by the pinned Ubuntu 24.04 base used in CI and Docker.
# - Source dependencies below are owned by this project and must use immutable
#   revisions. Do not add a second package-manager source for the same library.
set(PULSEGATE_YAML_CPP_VERSION "0.8.0")
set(PULSEGATE_YAML_CPP_REVISION "f7320141120f720aecc4c32be25586e7da9eb978")
set(PULSEGATE_GOOGLETEST_VERSION "1.17.0")
set(PULSEGATE_GOOGLETEST_REVISION "52eb8108c5bdec04579160ae17225d66034bd723")
set(PULSEGATE_GOOGLETEST_SHA256 "745c55415660044610f7fcd3af7a6420d5de16a7dbb9ebfe2e131275676232be")

# Configuration is parsed through one project-owned boundary. Pinning a commit
# avoids silently changing YAML semantics when a moving dependency tag changes.
# yaml-cpp 0.8.0 still declares compatibility with CMake 3.5; CMake 4 requires
# this explicit policy floor when configuring that third-party project.
set(CMAKE_POLICY_VERSION_MINIMUM 3.5 CACHE STRING "" FORCE)
set(YAML_CPP_BUILD_TOOLS OFF CACHE BOOL "" FORCE)
set(YAML_CPP_BUILD_TESTS OFF CACHE BOOL "" FORCE)
set(YAML_CPP_INSTALL OFF CACHE BOOL "" FORCE)
FetchContent_Declare(
  yaml_cpp
  GIT_REPOSITORY https://github.com/jbeder/yaml-cpp.git
  GIT_TAG ${PULSEGATE_YAML_CPP_REVISION} # yaml-cpp ${PULSEGATE_YAML_CPP_VERSION}
  GIT_SHALLOW TRUE
)
FetchContent_MakeAvailable(yaml_cpp)
# yaml-cpp 0.8.0 emits -Wshadow diagnostics with the Clang version on the
# Ubuntu 24.04 GitHub runner. It is a third-party interface, so expose its
# headers as SYSTEM to keep -Werror focused on PulseGate source files.
get_target_property(PULSEGATE_YAML_CPP_INCLUDE_DIRS yaml-cpp INTERFACE_INCLUDE_DIRECTORIES)
if(PULSEGATE_YAML_CPP_INCLUDE_DIRS)
  set_property(
    TARGET yaml-cpp
    APPEND
    PROPERTY INTERFACE_SYSTEM_INCLUDE_DIRECTORIES
      "${PULSEGATE_YAML_CPP_INCLUDE_DIRS}"
  )
endif()
message(
  STATUS
  "PulseGate dependency: yaml-cpp ${PULSEGATE_YAML_CPP_VERSION} (${PULSEGATE_YAML_CPP_REVISION})"
)

# Private async access logger with discard_new and per-pool discard counters.
set(PULSEGATE_SPDLOG_REVISION "486b55554f11c9cccc913e11a87085b2a91f706f")
set(PULSEGATE_SPDLOG_SHA256 "d2fef585c9879dd239dc498e2e8a1e22982b3ed67b2d14e78622b7ef25bdfdfa")
set(SPDLOG_INSTALL OFF CACHE BOOL "" FORCE)
set(SPDLOG_BUILD_EXAMPLE OFF CACHE BOOL "" FORCE)
set(SPDLOG_BUILD_TESTS OFF CACHE BOOL "" FORCE)
set(SPDLOG_BUILD_SHARED OFF CACHE BOOL "" FORCE)
set(SPDLOG_DISABLE_DEFAULT_LOGGER ON CACHE BOOL "" FORCE)
FetchContent_Declare(
  spdlog
  URL https://codeload.github.com/gabime/spdlog/tar.gz/${PULSEGATE_SPDLOG_REVISION}
  URL_HASH SHA256=${PULSEGATE_SPDLOG_SHA256}
  DOWNLOAD_EXTRACT_TIMESTAMP TRUE
)
FetchContent_MakeAvailable(spdlog)
target_link_libraries(spdlog PRIVATE PulseGate::sanitizers)
set_property(TARGET spdlog APPEND PROPERTY INTERFACE_SYSTEM_INCLUDE_DIRECTORIES
  "$<BUILD_INTERFACE:${spdlog_SOURCE_DIR}/include>")
message(STATUS "PulseGate dependency: spdlog 1.16.0 (${PULSEGATE_SPDLOG_REVISION})")

# Keep prometheus-cpp's generic option names local to the dependency.
function(pulsegate_add_prometheus)
  set(BUILD_SHARED_LIBS OFF)
  set(ENABLE_PULL OFF)
  set(ENABLE_PUSH OFF)
  set(ENABLE_COMPRESSION OFF)
  set(ENABLE_TESTING OFF)
  set(GENERATE_PKGCONFIG OFF)
  set(PULSEGATE_PROMETHEUS_REVISION "e5fada43131d251e9c4786b04263ce98b6767ba5")
  FetchContent_Declare(
    prometheus_cpp
    URL https://codeload.github.com/jupp0r/prometheus-cpp/tar.gz/${PULSEGATE_PROMETHEUS_REVISION}
    URL_HASH SHA256=6a55f336786fb0b4d162532e028fcc15e37f44bd1e145d0c749e1cde8ef7015f
    DOWNLOAD_EXTRACT_TIMESTAMP TRUE
  )
  FetchContent_MakeAvailable(prometheus_cpp)
  target_link_libraries(core PRIVATE "$<BUILD_INTERFACE:PulseGate::sanitizers>")
  set_property(TARGET core APPEND PROPERTY INTERFACE_SYSTEM_INCLUDE_DIRECTORIES
    "$<BUILD_INTERFACE:${prometheus_cpp_SOURCE_DIR}/core/include>"
    "$<BUILD_INTERFACE:${prometheus_cpp_BINARY_DIR}/core/include>")
  message(STATUS "PulseGate dependency: prometheus-cpp 1.3.0 (${PULSEGATE_PROMETHEUS_REVISION})")
endfunction()
pulsegate_add_prometheus()

if(PULSEGATE_BUILD_TESTS)
  # Always fetch this hash-verified archive. A system GTest may be convenient,
  # but silently selecting it would make test behavior vary across developers.
  set(INSTALL_GTEST OFF CACHE BOOL "" FORCE)
  set(BUILD_GMOCK OFF CACHE BOOL "" FORCE)

  FetchContent_Declare(
    googletest
    URL
      https://github.com/google/googletest/archive/${PULSEGATE_GOOGLETEST_REVISION}.tar.gz
    URL_HASH SHA256=${PULSEGATE_GOOGLETEST_SHA256}
    DOWNLOAD_EXTRACT_TIMESTAMP TRUE
  )
  FetchContent_MakeAvailable(googletest)
  message(
    STATUS
    "PulseGate dependency: GoogleTest ${PULSEGATE_GOOGLETEST_VERSION} (${PULSEGATE_GOOGLETEST_REVISION})"
  )
endif()
