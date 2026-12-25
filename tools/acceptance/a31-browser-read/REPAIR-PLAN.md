# A3.1 imported gateway browser worker dependency repair (candidate; actual unverified)

This is a test-tool repair for a browser dependency execution location.
The public source projection includes no historical acceptance receipts or live
outcome evidence. Browser, SQL and RID gates are still required at runtime.
The fixed container identity 1001:1001 must be proven by the actual owned
pinned browser container.

## Confirmed source-level incompatibility

- [Compose v2.40.3 create.go](https://raw.githubusercontent.com/docker/compose/v2.40.3/pkg/compose/create.go)
  lines 222–229/290 preserve service tmpfs option strings in HostConfig.Tmpfs.
- [Engine docker-v29.1.3 oci_linux.go](https://raw.githubusercontent.com/moby/moby/docker-v29.1.3/daemon/oci_linux.go)
  lines 489–501 supply default noexec/nosuid/nodev and merge later explicit flags;
  [go.mod](https://raw.githubusercontent.com/moby/moby/docker-v29.1.3/go.mod)
  pins mount v0.3.4, whose [flags_unix.go](https://raw.githubusercontent.com/moby/sys/mount/v0.3.4/mount/flags_unix.go)
  lines 14–21/70–108 prove later explicit exec overrides noexec.
- Original /tmp tmpfs has rw/nosuid/nodev/size=768m/mode=1777 with no exec,
  while pip installs exact native CPython3.12 AMD64 greenlet and Playwright's
  bundled Node executable under /tmp/a31-pydeps-$mode. [Linux mmap(2)](https://www.man7.org/linux/man-pages/man2/mmap.2.html)
  documents EPERM for PROT_EXEC on a no-exec mount; the exact greenlet
  [3.5.5 source](https://raw.githubusercontent.com/python-greenlet/greenlet/3.5.5/src/greenlet/__init__.py)
  imports its native extension. Playwright official pinned
  [sync implementation](https://raw.githubusercontent.com/microsoft/playwright-python/v1.62.0/playwright/_impl/_sync_base.py)
  imports greenlet and its [driver implementation](https://raw.githubusercontent.com/microsoft/playwright-python/v1.62.0/playwright/_impl/_driver.py)
  uses bundled Node. This is a deterministic configuration defect; it is
  consistent with the earlier ImportError but not proof of the historical exact module.
- Four exact locally installed package versions were independently observed
  at about 143.68 MiB per mode. Two mode-private installs are preserved,
  so new fixed 384 MiB cap; actual free bytes and inode admission are required,
  no dynamic expansion or reuse of previous mode's target.

## Minimal additive changes

Original gateway seam V3 (manifest 9dfbe36df890a0eb3f5ba6d0ae7b56e51ee18417868a15263e0f0ff6cd151627),
original V2 runner (1c1dceea39f112e20b6f26b24603104e7fc0f1de6eb24a89ba7f9ff4be755005),
product source, verified imported gateway, official image/4 wheels and seccomp
remain unchanged. The new additive sidecar verifies their existing hashes and
original generated worker hashes. It deterministically derives only
worker-entry.sh, browser_contract.py and browser_read_probe.py, adds one
diagnostic module; lock records all eight generated input byte hashes.
Original outcome/success schema, HTTP guards, same-origin/auth/CSRF/RID,
SQL and cleanup gates retain meaning. Effective and prior staged worker hashes
are recorded separately. No new daemon/network/service or retry fallback.

- /tmp now explicitly noexec as it already was by source semantics; size 768 MiB unchanged.
- Single distinct /a31-pydeps tmpfs: rw,exec,nosuid,nodev,size=384m,mode=0700,uid=1001,gid=1001.
  Only fixed verified wheel contents go here, direct/proxy separate own directories.
  No Chrome sandbox flags changed; cap-drop-all, readonly root, seccomp2, NNP,
  network isolation, memory2GiB, owner/CID proofs and ordinary tmpfs remain.
- Exact raw and normalized Compose tmpfs options, exact live HostConfig/mounts
  validated before projecting only the verified extra policy out of a deep copy
  for the unchanged original validator. Original model actually used to start
  services. Actual worker statvfs checks effective NOEXEC/NOSUID/NODEV,
  distinct devices, bounded size, private owner/mode, free bytes/inodes before pip;
  verified actual mount evidence is required for successful worker pass.
- Existing pip --require-hashes/no-index/no-deps/binary-only and wheel SHA checks
  retained, no resolver or package build. Actual Python ABI, package provenance
  in mode target, exact four imports, greenlet native ELF/file mapping/loaded module,
  Node actual driver API path+CLI binding (reject all PLAYWRIGHT_NODEJS_PATH overrides), ELF/executable and bounded real --version, bundle hash, actual sandboxed
  Chromium version and phase/context/CDP/page execution recorded as fixed safe
  stage/boolean diagnostics. No raw failure strings, requests, credentials,
  URL, stderr, or arbitrary data; exception classes and recognized category
  enum only. Shell failure entry stages and result-write failure are safe fixed
  envelopes. The existing actual successful business proof is still required.
- Before reading startup diagnostics the outer rechecks owned daemon/CID and
  image binding. Reads only exact named private results after worker returns;
  failure result is parsed only if its prior stdout hash/length matches and
  persists only allowlisted gate/class. No extra business requests.
- Original gateway V3 verified import/host gates are still mandatory (same
  fresh machine/daemon boot or explicit persistent approved flag and actual
  reinspection). Actual runtime local alias identifies the same verified ELF.
  The sidecar does not pull, build, load, tag or broaden target rights.

## Explicit command (authorization separate)

Copy these six reviewed files beside the intact ECS V2 original and verified
gateway import V3 original in a new private stage. Run the prior explicit
gateway_import_seam invocation with entry script replaced by:

    python3 -B browser_dep_seam.py --browser-deps-exec-repair --expected-browser-deps-repair-sha <approved manifest SHA> <all original gateway import V3 args unchanged>

Do not rewrite the previous manifests. Each proof hash, actual source files,
target receipt and audit triplet remain separately gated. Missing or unknown
input, mount problem, nonzero worker, or incomplete startup/actual business
receipt fails closed; no automatic retry.

## Pure / config-only QA

test_browser_dep_repair.py exercises real immutable-source derivation,
POSIX shell syntax, exact policy projection and synthetic false flags,
wrong owner/mode/size/extra mount, error classification, no secret text,
Node command nonzero rejection and full success receipt scope.
Optional --synthetic-config uses only real Compose2.40.3 version/config with
a deliberately nonexistent Docker socket and fixed synthetic inputs: no
daemon, image, configuration change or real service. Actual live mounted
flags and browser startup remain to be independently verified at runtime.


The optional config-only QA is the same model/validator exercised by the
pure tests, and requires the actual Compose version 2.40.3; its separate
evidence is not part of this source-only public checkpoint.
greenlet_native_mapping denotes mount flags/file admission; actual loaded
extension path separately proves native import, not an instrumented mmap trace.

This public source projection preserves the independently reviewed runtime code,
test code and deterministic worker hashes, but excludes historical receipt
content. Its public manifest differs from the private execution handoff only
because this PLAN is neutral. It depends on exact ECS V2 original and verified
gateway V3 source locks identified above, obtained independently. A public
source checkpoint is not a recorded successful target run.
