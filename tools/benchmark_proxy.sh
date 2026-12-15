#!/usr/bin/env bash
# Run from the repository root. Go is needed only by this Linux benchmark.
set -euo pipefail
if [[ ${1:-} == --help ]]; then
  cat <<'HELP'
Usage: tools/benchmark_proxy.sh [new-output-directory]
Environment defaults:
  WORKERS=4 CLIENTS=100 TRIALS=3 WARMUP=5s DURATION=15s
  PULSEGATE_BIN=build/p0-release/app/pulsegate
  GOCACHE, GOMAXPROCS as supported by Go
All listeners use loopback and ephemeral ports. See benchmarks/README.md.
HELP
  exit
fi
cd "$(dirname "$0")/.."
bin=$(realpath "${PULSEGATE_BIN:-build/p0-release/app/pulsegate}")
[[ -x $bin ]] || { echo "Missing executable: $bin" >&2; exit 1; }
workers=${WORKERS:-4}
clients=${CLIENTS:-100}
trials=${TRIALS:-3}
warmup=${WARMUP:-5s}
duration=${DURATION:-15s}
[[ $trials =~ ^[1-9][0-9]*$ ]] || exit 2
out=${1:-benchmarks/results/proxy-$(date -u +%Y%m%dT%H%M%SZ)}
mkdir "$out"
out=$(realpath "$out")
{
  date -u
  git rev-parse HEAD
  git status --short
  uname -srm
  lscpu
  grep MemTotal /proc/meminfo
  go version
  cmake --version
  c++ --version
  "$bin" --version
  sha256sum "$bin" tools/{benchmark_proxy.sh,proxy_load.go}
  grep BOOST_LIB_VERSION /usr/include/boost/version.hpp || true
  grep 'set(PULSEGATE_YAML_CPP_REVISION' cmake/Dependencies.cmake
  echo "GOMAXPROCS=${GOMAXPROCS:-auto} WORKERS=$workers CLIENTS=$clients TRIALS=$trials WARMUP=$warmup DURATION=$duration"
} > "$out/environment.txt"
go build -o "$out/load" tools/proxy_load.go
cd "$out"
echo "Results: $out"
trap 'rm -f ./load' EXIT
run() {
  local cmd=(./load -gateway "$bin" -hz "$hz" -workers "$workers" -clients "$clients"
             -warmup "$warmup" -duration "$duration" -trial "$i" -mode "$1" -bytes "$2")
  printf '%q ' "${cmd[@]}" >> commands.txt
  printf '\n' >> commands.txt
  "${cmd[@]}" 2>>gateway.log | tee -a trials.jsonl
}
hz=$(getconf CLK_TCK)
for ((i=1;i<=trials;i++)); do
  for mode in direct close reuse slow-upstream; do run "$mode" 4096; done
  for size in 262144 1048576; do run reuse "$size"; done
  for size in 4096 262144 1048576; do run slow-reader "$size"; done
done
