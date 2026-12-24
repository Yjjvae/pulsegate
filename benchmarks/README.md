# Benchmark assets

`tools/benchmark.sh` starts a Release PulseGate instance with access logging
disabled, warms it up, and stores raw `wrk` output plus the environment in a
timestamped `results/` directory. The results are intentionally ignored: copy
the relevant numbers and full methodology into a versioned document under
`docs/benchmarks/`.

Run the local health check worker comparison after building Release:

```bash
cmake --preset release
cmake --build --preset release
PULSEGATE_BIN="$PWD/build/release/app/pulsegate" tools/benchmark.sh --workers 1,2,4,8 --trials 3 \
  --connections 100 --load-threads 2 --warmup 5s --duration 15s
```

Set `WRK_BIN=/path/to/wrk` when `wrk` is not on `PATH`. Do not compare results
from different machines, kernels, compiler versions, or server configurations.

## Proxy baselines (P0–P4)

Run from the repository root on Linux. The proxy harness needs Bash, Go 1.20+
(standard library only), CMake, a C++ toolchain, Git and util-linux. Go is only
used by the benchmark. Python 3 runs the separate low-volume mock diagnostics.
Use a fresh build directory after a checkout moves.

```bash
cmake --preset release
cmake --build --preset release --target pulsegate --parallel 4
export PULSEGATE_BIN="$PWD/build/release/app/pulsegate"
go test tools/proxy_load.go tools/proxy_load_test.go
python3 tools/reproduce_proxy.py
TRIALS=1 WARMUP=100ms DURATION=400ms tools/benchmark_proxy.sh
tools/benchmark_proxy.sh
```

The last command runs 27 trials (allow about ten minutes). Use a **new**
output directory for each run. The default is under benchmarks/results/.
An explicit relative output directory is resolved from the project root.
Use tools/benchmark_proxy.sh --help for overrides. PULSEGATE_BIN overrides the
gateway executable for both scripts. Keep the original build/p0-release intact.
Python diagnostics report observed outcomes. Inspect them for expected behavior.

Each trial uses a fresh process with an in-process HTTP/1.1 fixture and
closed-loop clients on loopback. Proxy trials launch a separate gateway.
Traffic uses the same GET path, deterministic bytes, downstream keep-alive,
no compression, no cache or rate limits, and disabled gateway access logs.
The default run uses 100 clients, four workers, five seconds of warmup and
15 seconds of measurement. Clients reconnect after warmup. Gateway health,
breaker and upstream pool state persist across that boundary.

| Mode | Payload | Change |
| --- | --- | --- |
| direct | 4 KiB | No gateway |
| close | 4 KiB | Upstream sends Connection: close |
| reuse | 4 KiB, 256 KiB, 1 MiB | Upstream allows reuse |
| slow-upstream | 4 KiB | Upstream waits 20 ms before each business response |
| slow-reader | 4 KiB, 256 KiB, 1 MiB | Client consumes at most 512 KiB/s per response, including a final pacing delay |

Check trials.jsonl for one record per completed trial. Count only complete,
byte-verified 200 responses as successes. P50/P99 and TTFB are nearest-rank
percentiles for successes in microseconds. Null means no successes. Elapsed
time includes draining outstanding requests. The client timeout is 5 s.
Transport errors and invalid bodies are separate from HTTP response codes.
A high 503 count can indicate rapid rejection with little upstream activity.
Use new_connections together with upstream_requests. Both exclude probes.
CPU is based on the process CPU tick delta across measurement, with 100%
per logical core. Peak RSS is Linux VmHWM including warmup. For direct runs
these resource figures include both driver and fixture. For proxy runs they
cover only PulseGate.

After timing and process sampling, the driver reads `/metrics` for
`peak_body_frame_bytes`. This is the high-water mark of simultaneous downstream
body writes including chunk framing and warmup. It excludes headers, the final
zero chunk, input buffers, allocation overhead and kernel buffers. Direct runs
and gateways without the metric report null. See [P0](../docs/benchmarks/p0-proxy-baseline.md),
[P1](../docs/benchmarks/p1-proxy-baseline.md), [P2](../docs/benchmarks/p2-proxy-baseline.md)
[P3](../docs/benchmarks/p3-proxy-baseline.md) and [P4](../docs/benchmarks/p4-proxy-baseline.md) results.
The [P5 two-gateway experiment](../docs/benchmarks/p5-redis-quota.md) checks a shared quota under fixed load and does not measure maximum throughput.

## Configuration preflight

The benchmark drivers already generate YAML and use `--config FILE`. For
versions supporting offline preflight (PR 04 onward), use the actual executable
under test to check a saved trial without binding its port or contacting the
fixture:

`"$PULSEGATE_BIN" --check-config PATH_TO_TRIAL.yaml` (set `PULSEGATE_BIN` to an
explicit absolute executable path for that version). P1 `a6a13b4` predates
`--check-config`; instead, check its generated YAML by starting **that version**
in an isolated loopback fixture and verifying the complete upstream response.
Do not use a newer binary's preflight as evidence for P1. The harness records
the tool checkout SHA and tested binary SHA-256; when using an executable from
a different checkout, separately record its source SHA and build options.
See [configuration migration](../docs/config-migration.md).

## Access log comparison

The default `-log-level critical` in `tools/proxy_load.go` keeps access logging
disabled for baseline runs. Use `-log-level info` to enable JSON access logs and
redirect stderr to a separate file per trial. Each result records `log_level`.
See the [PR 09 comparison](../docs/benchmarks/p4-logging.md).
