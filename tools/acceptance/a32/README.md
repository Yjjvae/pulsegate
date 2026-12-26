# A3.2 real permission, session and attachment candidate (offline preparation)

**Status: reusable test-source update; not a new actual run or release pass.**
The native timestamp, strict empty-query log normalization, strict disposable
Viewer seed and bounded HTTP/log receipts in this directory are carried from
the source used for the successful separate 70-API ECS acceptance of the
PulseGate public-authority candidate (`314935a`, Redmine 6.1.7, PostgreSQL 18.7).
That run completed 35 cases per direct/proxy arm (21 success + 14 expected
denials per arm), four attachment bindings and independent SQL/file/RID/log
and cleanup gates. It ran no Chromium sessions. A prior four-browser success
used a different seed; later strict-fixture proxy browser runs had unresolved
network quiet failures. **Do not combine them into a single full A3.2 pass.**
This patch reuses only generic test code, not actual receipts or host admission.

For the next authorized live run, freeze the selected candidate, generated
backend and actual target image/binary/host proof afresh. For an explicitly
approved API-only scope, use a fresh owned strict seed and the original
`Business.api(seed[0])` exactly once; retain all 70 ordered case, response,
SQL, file, ACL and independent log gates, original cleanup and nobody else's
resources. The idle original browser service may be kept for the fixed
topology, but do not launch a browser or apply a dedicated browser rule.
Only claim an independent API-only pass after real 70/70 and cleanup;
combined/browser/full/release flags remain false. The private reviewed
API-only integration entry wraps this code and validates exact per-run proofs.
It is intentionally **not** a generic executable here: the public
`run_a32.py` still binds the historical exact V1 backend and its 4+70 scope;
do not substitute arbitrary source/hash/identity values or weaken that gate.
Use a separately reviewed candidate-bound launcher with fresh admission,
not copied historical host paths/credentials/pins. The full A3.2 same-fixture
browser + API goal and browser diagnosis remain separate pending work.

The original order and all existing oracle/status/peer/RID/SQL/file gates
remain intact. This is separate from historical V9/V10/A3.1 business/recovery
evidence. It does not repeat positive CRUD or stop/restart; attachment linking
is four positive mutations, not a claim of no writes.

## Historical backend provenance and continuing isolation

- PulseGate source commit `2c695443a9acc9a338aa02ebf42b1cd8b8c5b55c`,
  tree `be4a67804c30012baf2462c3efdeb7f232973cc1`. Reconstruct exact
  Git archive in the reviewed backend's **private** runtime, verify SHA
  `f129de943e0d86314e248c77487ca17e2a80bf3ff1c825bde0a6f72b47fcaf13`.
  Do not transport source archive in this source-only stage.
- Original v2 fixture and API contract preserved, with native timestamp parsing
  and the strict disposable role policy explained above. Current contract manifest
  `5c6068844cc6d4ddfbdd31c541b5424da3cbc91f0addf67cd54ef53c6bcb4b10`. The historical `SOURCE-LOCK.json` remains provenance,
  not ready/admission evidence for a new candidate.
- Actual launcher requires EXACT A3.1 ECS offline OCI adapter **V1** manifest
  `096e4a2e63712bf544c8028d684012351fdaf22afe98cea47d639bcc832f160c`,
  including V3 original manifest `8d6f1855b482d8d8f6c056c42eaa33cbfcfe1aa4d8a5e27c2b97e2d6c96fc694`.
  V2 additionally verifies before any backend import that the deployment root
  is canonical, owner-only 0700, and contains exactly both verified
  manifest unions, both manifests and independently exact reconstructed
  source.tar. Unknown files/directories, symlinks/hardlinks, writable-other
  objects and preexisting foreign backend modules fail closed. Put the
  transferred source-only tar outside the expanded root.
  That adapter was separately static/pure reviewed; its real runtime is
  pending, and any later backend version requires new freeze/review, not an
  argument substitution. All host/machine/boot/socket/UID/GID/ACL, offline
  import receipt/persistent explicit approval, actual OCI digest→selected
  manifest/DiffIDs→full running CID, no-pull Compose, exact build/source
  provenance, CPU/memory/disk budget, ownership, no published ports, internal
  IPv4 isolated bridge, namespace, unique volumes, independent existing
  resource projection and cleanup remain inherited. No external traffic,
  Docker socket inside containers, daemon modifications, broader user data,
  or image pulls. Build may still require repository-fixed apt/FetchContent
  network dependencies; no alternate builder/registry or blind retry.
- A32 process-only derived V10 constructor changes exactly two literals:
  `a31-` project marker to `a32-`, and output tag `pulsegate-a31:` to
  `pulsegate-a32:`. The original V10 readiness Client independently hard-codes an A31 logical
  authority. V2 additionally derives exactly its one authority literal to
  A32 (actual original client.py SHA `025164f9f550335b48fe8e8be04d9fecfa4d415f109d8144e5e0bc3dca6d5492`), preserves request, redirect, cookies, timeout and transport.
  Dedicated process changes matching project marker pattern
  only; original files unchanged. Private generated seed/transport in their
  original exact mount paths are replaced atomically before any service start.
  Original backend constructor cleanup remains inode/marker bound. Browser
  receives additional read-only source inputs; fixed wheelhouse/seccomp and
  original isolation/actual browser guard are unchanged. Reuse actual pinned
  official browser image and same four wheel versions. Do not copy previous
  credentials, DBs, attachments, images from other candidates, or evidence.
- `seed_a32.rb` deliberately new seed: production Redmine 6.1.7.stable,
  SECRET_KEY_BASE four-way key contract, fresh project/issue/membership/
  attachment/journal tables, default loader, setting DB/getter readback, four
  private projects, writer Manager on all, viewer exact `view_issues` only
  on two shared projects, active nonadmin users. Inside this *fresh owned*
  synthetic database only, prove official Non member 17 and Anonymous 12
  defaults and actual global action mapping, remove exactly the three mapped
  grants (`add_issues`, `add_issue_notes`, `add_messages`), then prove actual
  global create/upload/add writer true and viewer false; independent SQL exact
  built-in sets at seed and final. No production role changes. Seed 8 exact known issues with
  two open plus one closed per shared project and one hidden in each
  restricted project, missing issue independent absence. Actual seed
  phase receipts, Ruby syntax, global membership role, active project,
  module/tracker lists, viewer issue visibility and PostgreSQL18.7 safe
  read-only projection must pass before any credential-bearing browser/API
  request. Full membership/current settings are rederived from fresh DB.
  No raw Ruby exception, SQL row, secret or generated account data persisted.
  A failed seed records only controlled ordered phase enum prefix, last
  phase class, real return code or unknown and explicit unknown partial
  state; malformed/missing diagnostics never become success.

## Original combined execution gates (historical launcher)

1. New browser actor sessions before attachment mutation. Four fresh browser
   contexts run in the same disposable project, actual CDP Fetch pre-send
   allowlist and Network terminal redirect chain, real peer and port,
   actual DOM account identity, real CSRF token from form exactly submitted,
   observed Host/Origin/Referer validated (missing observation is not faked),
   password only stdin and transient memory; never Basic/API key in browser.
   Pre-login protected redirect and actual post-logout protected failure,
   fresh login form w/o back_url, login POST302→my/page200, refresh,
   logout confirmation form+CSRF POST302→/; fixed 6.1.7
   WelcomeController requires login and therefore expected secondary GET /
   302→/login with exact root back_url, not a fictional root200. Final GET
   /my/account redirects with exact own account back_url. Only viewer
   shared issue positive and restricted403 negative plus protected markers
   absent in response and DOM, actual same-context identity. No external
   network, redirect, access-key header, issue write, or arbitrary route.
   Full per-session dynamic events and CDP chains/RID/peer plus independent
   real new Rails+gateway log append-set and before/after SQL+physical
   attachment inventory, including static asset limits. Static query
   version strings are validated in memory, not persisted; only the safe
   query category is correlated. Each browser context closes and original
   idle container/process identity is rechecked. Offline pip inside the
   owned worker is via locked wheels only, no-index/no-deps/fixed hashes,
   temporary per-session HOME/deps discarded after worker returns.
2. Exactly 70 API cases from original contract, 35 per mode, direct all
   first then proxy. Original V10 transport worker digest fixed, generated
   narrow method/routes/body proof only. Actual HTTP/1.1 fixed peer, route,
   strict inter-chunk CRLF/zero-frame terminal checks, bounded recognized trailers, no chunk extensions in this locked workload, and Content-Length checks; request body SHA computed
   by the actual worker from decoded bytes and checked in Oracle, not
   inferred solely from planning. Anonymous and wrong synthetic identity
   only intended denial, no credential reuse. No HTTP/writer replay
   after ambiguous request, response or timeout. All statuses/body
   semantics checked by the same strict Oracle. Native PostgreSQL JSON timestamp
   accepts only the full naive timestamp with zero to six fractional digits;
   only the temporary parsed value is padded, while raw snapshot string and
   exact before/after hashes stay unchanged. Log normalization treats zero query
   fields as an empty tuple and keeps the original strict nonempty parser.
   Safe shape diagnostics keep fixed categories/counts, never raw values.
   HTTP receipts add observed version, body byte count/empty, media category
   and header-presence booleans without relaxing any status/body gate. API responses kept
   transiently; no API key, Cookie, CSRF, upload token, raw payload,
   raw header, raw SQL, credential or uncontrolled exception persisted.
   Each API attempt has independent exact pre/post DB and physical
   attachment-volume check. Bound full regular-file traversal in the
   actual mounted app volume; SQL disk filename/dir exact reference
   mapped to a real file size and SHA, no symlinks, no unknown new
   regular file, no hidden extra attachment. Initial known empty-attachment
   volume baseline permits existing innocuous image-initialized files
   only if their full path hashes/sizes/hashes stay identical. Pointer
   paths remain memory-only. Four actual 32768-byte mixed binary/UTF-8
   files, exact metadata, upload token, attach binding, four attachment-only
   journal/detail records, exact download bytes and denied access. SQL
   independently checks full fixed business projection; excludes unrelated
   session/token/auth profile fields, not a claim of whole database equality.
   Final 8 issues/4 attachments/4 journal/4 detail, exact 42 success/28 expected
   denial, no added/deleted issue/subject/status mutation.
3. Global new RID uniqueness joins readiness, all browser events and all API
   requests. Independent append-prefix log snapshots per actor session and
   mode, only background health allowed to cross boundaries. On failed
   API transport/write, attempt vs completed count recorded, best-effort
   independent read-only snapshot where identities and deadline permit;
   no replay. Partial/unknown state never passes. All code outputs
   constrained safe projections; no raw stdout/stderr of service or
   seed and no secret-bearing private runtime archived. Inherited
   exact cleanup after success or failure; any uncertain server build,
   unknown ownership or residue blocks handoff and requires manual scope
   check, not broad prune or rollback. Existing resource projections remain.
4. New unique result envelope and new fixture. Actual human operator
   controls exclusive window, instance/budget and precise source SHA.
   Prefer no competing work. Fresh gateway build up to 1200s, service
   start up to 300s, seed up to 180s, four browser worker commands at most
   300s each (inner 240s, independent 5s kill-after), API each wire operation
   at most15s plus actual SQL/volume/log work. The original 2700–3300s
   runner while keeping ≥300s outer reserve and 180s cleanup is a hard
   cap, **not guarantee that worst-case sums fit**. Historical combined-run budget estimates are not a guarantee of future
   runtime or successful completion. If no remaining
   budget, end as incomplete; do not extend/retry without separately
   approved fresh window.

## Offline test reference provenance

The two reference browser modules below are **test-only** copies, with only
trailing blank-line EOF formatting normalized (actual complete AST equality);
the real worker always mounts the original reviewed backend-generated files.
The V10 transport source stays byte-exact. Original → normalized:

- browser_contract.py: `238aec86a3d39bf7681c0e27bd115a98678df023548e8ec0141fe03cfda56986` → `f2db765a8f8801e1943dd649f60b2bb10ec58d5e816084d4e424b8774de74c4a` (3 trailing LF byte(s) removed).
- network_guard.py: `f2aa0cc3b519c91e74170e8585a013a0940ab0305ca63c49e5e1875fadbd9332` → `3c4d6980c87822353806f9792d3d827d96f7f4b1b61f7ccfdf7cf91728235528` (1 trailing LF byte(s) removed).

## Offline and integration review entry points

`python3 -B -m unittest -q test_live.py` (pure 70-request policy, seed,
strict timestamp/query, bounded HTTP/log shape, permission and browser
contract/tamper regressions).
`(cd contract && python3 -B -m unittest -q test_a32.py)` (unchanged 16).
`python3 -B run_a32.py --check-offline-inputs --expected-a32-sha <approved SHA256SUMS>`.
`python3 -B test_backend_seams.py --backend-dir <exact V1 original backend>`
creates a new private temporary copy of only the verified backend union+source
archive, checks actual imported readiness clients in direct/proxy and bad
authority/port/foreign target, and seven exact-path/shadow/link/tar failures.
Never calls transport, SQL or Docker. The test removes only its own copy.
All are offline, not browser, Redis, DB, ECS or user PC. Ruby syntax cannot
be claimed from current cloud (no Ruby installed); mandatory actual
service ruby -c before running the seed. Pure checks on this public patch
do not revalidate the real backend/browser/SQL/Compose of a future candidate.
Exact backend install
source/seams may be pure inspected separately, with actual original
public archive on disk, no calls to Docker. Actual runner must be
independently reviewed and expressly approved **after** real A3.1
runtime confirmation. No new external service deployment or real data.
