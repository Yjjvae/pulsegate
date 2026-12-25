# A3.3 isolated read transport v3 — offline candidate, NOT actual acceptance

This is a **new adapter candidate** using the exact independently reviewed
A3.3 v4 pure core (SHA 50ca38c7a235dd8d3827ee666c74311e7f372a7436c2e57ce7adedd99cae2d67).
V2 supersedes v1 source lock 45a591cc2aa8bc6632968bf325cf5282ea6fc47068a2a0d7dea729efe85695ad; only pure written transport/core per-slot verification and tamper tests are added; scheduler/transport behavior unchanged.
No product changes, no deployments, no fault operations, no ECS, WSL,
Docker, HTTP connection or network access was executed for preparation.
12 synthetic tests use invented bytes and fake socket/selector/monotonic
time only; full fake Driver.run writes fresh temporary journal and
independently replays it. Actual transport behavior and scheduling on
the target restricted worker remain unverified. **Do not run live
without independent static review, controlled fixture validation,
external actual topology/provenance and a separately authorized window.**

## Reuse V10, no extra platform

Target is the same V10 restricted UID65532 Python worker, or an independently
reviewed matching restricted worker in its sole internal isolated Docker
bridge. No published ports, no Docker socket, no external route,
no IPv6 connectivity except loopback; actual host-side inspect must
validate project/worker/endpoint CID, image, user, network ID/name/internal
mode, endpoints and exact actual worker net namespace, routes, capabilities,
read-only root, no host mounts/socket and no concurrent old worker
or workload. Adapter requires a hash-locked external receipt and rechecks
inside its own actual namespace before/after. It cannot prove Docker
ownership or topology by receipt booleans alone; external actual
proof is mandatory and archive must verify those receipts, not trust
operator assertions. V10's existing per-request docker exec/readiness
retry RPC cannot provide fixed 1 Hz scheduling and is not used.

Prepare a fresh owned private directory (0700) in the worker's writable
scratch; copy exact adapter/core and fixture config/actual isolation
receipt as private files, check hashes, bind actual target numeric IPv4
within exact locked RFC1918 subnet prefix>=16 and interface, only port
3000 or 8080. No DNS, proxy, redirects, retries, arbitrary URLs, cookies
or mutating HTTP method. Logical business Host remains the locked
synthetic marker.test:3000. Target GET only known seeded issue JSON or
demo /api/hello. For actual business expected projection has id,
subject, description, project.id, author.id, status.id bound to A3.1
independent seed SQL. Use only the synthetic read-authorized account.
Supply Basic credential from a separate actual owned 0600 file
(`login`, `password`), not args, environment, archive, or source.
Delete only this synthetic credential via authorized external cleanup.
Never place real data in config or credential. No browser, app secret
or database mutation by this adapter.

Config exact fields see validate_cfg and pure test fixture (all test IP,
IDs, names, credentials invented). Required actual identity fields
`uid=65532`, `netns_sha256` sha of actual worker readlink,
`isolation_sha256` bytes of actual external preflight receipt,
`target_ipv4` and `subnet`; external receipt exact schema must bind
verified internal topology, no published ports, no docker socket,
actual run, worker namespace, target/subnet. No raw credentials
or real environment details in the source-only archive.

## Time/response/evidence

Plan is materialized at actual start from hash-locked config and mono/UTC
bracket, plan anchor precedes t0=anchor_after+200ms; plan SHA retained.
Static config locks slots, probe, synthetic expected fields, endpoint,
max admitted launch jitter, deadline dispatch/closure quality bounds
and optional operation envelope. Real measured timing is monotonic,
fixed 1Hz, independent nonblocking owned sockets with one selector.
Core uses absolute plan+5s; ready callbacks observed at/after deadline
are cancelled before reading/accepting; time includes connect, full
HTTP framing, body and assertion validation. Bounded body/wire/header;
strict HTTP1.1, CL, chunked (no extensions), or actual EOF; duplicate or
ambiguous framing, extra already-received bytes, invalid transfer,
compression, truncated body fail; no automatic retry or redirect.
A 200 result alone is not success; check exact body or projection with
strict JSON and exact types. Non-200 or transport failure failed slot.
Business missing actual response request ID is adapter error, not success.
Logical scheduler ID is *not* actual product request ID. Transport receipt
separately records actual valid response X-Request-Id, complete body
digest/size/framing, status, actual peer check, dispatch and owned
close/expiry. Missing actual RID on timeout remains unknown.
No assumed instance in journal; after actual run independently bind
gateway RID/method/path/status/outcome/upstream and gateway CID/epoch
to actual app CID's Rails Started/Completed and seed SQL read proof.
A gateway restart can reuse numeric IDs; external actual epoch evidence,
not naive run-wide RID renaming. Same read GET may have product internal
precommit retry; adapter never retries, but count gateway attempts and
final winner separately.

Cancel action offered by core, actual cancel_begin before unregistering
and closing only owned nonblocking socket, actual cancel_ack after local
FD close or failure. Local FD close is not proof remote application
stopped work; read-only target only. No socket reused. Late journal/disk
or selector/timer delay remains actual miss/deadline instrumentation
failure, no hidden extension. Append each journal/transport event and fsync;
partial output retained on any failure. Final actual pre/post route/boot,
closure, plan hash and independent written-journal replay must agree.
V2 also replays the written transport receipt against every core slot:
exactly one dispatch per actual start, exactly one terminal complete or
cancel, no receipt for missed/unknown never-started slots, request ID/
actual start/absolute deadline/status/kind/RID safety/peer/complete-body
digest and actual close or cancel invocation/ack timestamps must match.
No drop/duplicate/rewriting accepted merely because transport SHA matches.
V3 is a replay-only tightening relative to v2 (manifest SHA256
`06e86893d4701f7e7cbe65bc9b1fdcfc236ea0805922b2f14dc45dd68201d48f`).
Dispatch and cancel deadlines must be integer nanoseconds. A completed
zero-byte body must have the empty-body SHA and vice versa; framing
`none` is reserved for HTTP 204/304 and requires an empty body, and the
known exact demo SHA implies the exact demo byte length. This checks
parser-invariant receipt consistency, not independent reconstruction of
arbitrary framing or body length from a hash. No actual transport,
scheduler or network policy changed.
External actual CID/epoch/RID-to-business-log identity remains separate.
Missing final report/RC, source/target/worker proof, outer cleanup or
real transport smoke => evidence insufficient even if raw core replay
is syntactically complete. RC0 only instrumentation completeness, actual
service failures can be present. RC2 incomplete; RC1 tool/preflight
failure. No release claim.

If operation_kind != none, adapter consumes separate stdin JSONL control
messages `{"event":"operation_begin"}` and `{"event":"operation_end","checks":...}`.
It acknowledges after actual observation and persistence. These are
sampler receipt envelopes only (start before external action, end after
verification), NOT actual host action start/end. The independently
authorized outer operation runner must capture actual begin/verification
monotonic+UTC, exact image/config/DB/business proof, verify time-namespace
alignment, keep same host boot, and not block sampling. Actual operation
elapsed 30/60s working targets separate from sampler envelopes, contiguous
failure slots and ten-success stability; no continuous-unavailability
claim. External operation never executed inside adapter. Keep failure
and cancellation logs, no retry of write or quota effects.

## A3.3 / A3.4 actual prerequisites

A3.3 requires A3.1 actual authorized business fixture/login/readback
and A3.2 actual permissions/write/attachment gate where relevant, plus
same verified product/config and prelocked healthy rollback artifacts.
For dual apps, actually prove both CIDs healthy/authenticated same
database, shared attachment state, compatible session secret/config,
both receive correct new requests before fault. Independently lock
actual proxy/direct sampler instances on same monotonic host; zero-fail
read objective and actual app stop/restart with direct original app
first recovery -> its independently confirmed correct proxy business
reentry (<=10s working target). Don't infer from local gateway health.
Controlled writes and committed-write/lost-response, database unique
effects and attachment/body restoration separate actual evidence, no
automatic write retry; mock demo distinct from business. For shared quota
need actual compatible Redis-enabled previous healthy version, config,
key/schema/same-bucket token continuity, no fallback mixed in quota
guarantee, actual EVAL, errors and pending zero. Missing compatible
artifact, dual app prerequisites or actual provenance blocks that
scenario. P4 non-Redis rollback cannot prove shared quota. Stop and mark
not tested rather than improvise or consume the user's live session.

A3.4 may reuse this same read sampler after actual qualification:
**6600 slots at fixed 1 Hz = 110 minutes**, plus last slot settlement
and pre/post proof/cleanup. Do not truncate duration or stitch partial
runs. Separate prelocked low-rate controlled writes, periodic independent
read/DB checks, RSS/fd/connection/queue/metrics and post-idle state,
monitoring on/off comparison as specified by acceptance plan. This
read-only adapter cannot alone establish writes or leak/monitoring/Redis
stability. Need separately approved 110-minute window and bounded
archive/resource budget. If tonight remaining insufficient, defer A3.4
and A3.5 rather than compress or fake. A3.5 optional comparison only
after scope/actual artifact/identical workload proven; no download or
extra platform from this package.

## Offline verification and later authorized CLI

```sh
sha256sum -c SHA256SUMS
python3 -B test_http_sampler.py -v
python3 -B http_sampler.py --help
```

Later isolated worker invocation (placeholders only; not authorization
or execution evidence), with prelocked config hash and actual external
receipt:
```sh
python3 -B http_sampler.py --authorized-isolated-fixture \
  --config fixture.json --config-sha256 <PRELOCKED_SHA> \
  --isolation-receipt actual-isolation.json --auth-file private-auth.json \
  --out <FRESH_DIRECTORY_UNDER_OWNED_PRIVATE_PARENT>
```
Demo omits --auth-file. No actual fixture isolated smoke yet; before
formal fault or long-run sampling, validate actual worker with controlled
known response, slow/truncated framing, overlap, actual planned deadline
socket closure and complete no retry proof; no real user endpoint.
