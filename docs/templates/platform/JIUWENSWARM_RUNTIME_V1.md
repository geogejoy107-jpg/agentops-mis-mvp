# JiuwenSwarm bounded runtime candidate v1

Status: reviewed design candidate; no implementation exists.

Canonical: false.

Evidence date: 2026-08-24.

This document defines the minimum fail-closed boundary for using JiuwenSwarm
behind the existing AgentOps MIS runtime contract. It does not authorize a
third-party install, enable a provider, or treat stock JiuwenSwarm as a
production runtime. Every `MUST` below is a requirement for a proposed future
implementation, not a description of current product behavior.

## Frozen upstream identity

The candidate is the latest non-prerelease GitHub Release observed on the
evidence date:

```yaml
distribution: jiuwenswarm
version: 0.2.3
release_tag: release_0.2.3
release_id: 353913789
release_published_at: 2026-07-14T16:03:06Z
annotated_tag_object: bd6f758f57aead3812a784a5b5ea60b6bbfe73c9
source_commit: 048945398cc10d10626f6593085c33413af5421e
source_tree: 0cfc835ac070a5f8549b675538f326015f21696e
wheel_filename: jiuwenswarm-0.2.3-py3-none-any.whl
wheel_size_bytes: 20474783
wheel_sha256: b0bb02b030e66a5a12c492ff5a06e91c0f9e207d49dce93bcc174a76916c3430
requires_python: ">=3.11,<3.14"
openjiuwen_pin: "0.1.16"
```

The annotated tag and commit contain PGP signatures, but GitHub reports both
as `verified=false` with `reason=unknown_key`. The Release has no independent
signed checksum, SBOM, or provenance asset. Receipts must preserve that
limitation and must not say that the upstream signature was verified.

The `develop` branch is not an acceptable substitute. At the evidence date it
identified itself as `workswarm 0.2.5.beta1` and depended on the OpenJiuwen
agent-core `develop` branch rather than an immutable release.

## Ship decision

Stock JiuwenSwarm is denied as a production runtime. Its observed defaults and
runtime semantics conflict with MIS authority requirements:

- permissions can be disabled while default decisions are allow;
- team permissions can be disabled and the updater can remain enabled;
- member workspaces can observe mutable skills through shared symlinks;
- distributed mode can silently degrade to local execution;
- Team resume is represented as a later message, not a first-class resume
  operation;
- pause success cannot be inferred from the public boolean result alone;
- A2A uses in-memory stores, an unbounded wait path, and cancellation that does
  not prove propagation to the inner runtime; and
- E2A shapes can carry raw bearer tokens, headers, and unconstrained metadata.

Production use therefore requires a dedicated bounded sidecar that does not yet
exist. AgentOps MIS Core MUST remain the only authority for lifecycle,
ToolCall, PreparedAction, Approval, Artifact, Audit, receipt, budget, and
permission decisions.

## Authority and data-plane invariants

The proposed sidecar MUST preserve all of these invariants:

1. Its control API accepts only MIS identifiers, immutable Artifact references,
   canonical hashes, bounded integers, schema-defined decimal strings, and
   one-time intent envelopes. It rejects raw prompts, responses, credentials,
   private messages, transcripts, provider headers, and arbitrary metadata.
2. The sidecar has no direct access to the Core database and cannot mint Core
   identities. Core creates every RuntimeRequest, ToolCall, PreparedAction,
   Approval, Artifact, Audit, and purpose-bound execution receipt.
3. Core resolves `input_ref` through a workspace/run-scoped Artifact broker and
   gives the isolated worker a short-lived, single-purpose read grant. The
   sidecar control process never receives or persists the content body.
4. Every upstream tool intent is projected to Core before execution. `allow`
   still creates a Core ToolCall and Audit and records its result Artifact;
   `deny` creates a denied ToolCall/Audit without upstream execution; `ask`
   pauses upstream work and binds an exact PreparedAction and action hash to a
   still-current, unexpired, unrevoked, scope-matching Approval.
5. Checkpoints, tool results, and final outputs are uploaded through the Core
   Artifact broker. Core reads back the exact object size/hash and only then
   binds the Artifact ID into the runtime receipt. The sidecar cannot declare
   an opaque upstream path to be an Artifact.
6. Every control operation is idempotent on a workspace-bound operation intent.
   An uncertain result is reconciled and is never blindly resent.
7. State changes are accepted only after upstream readback. A return value from
   pause, cancel, resume, or delete is not evidence of the state change.
8. Missing dependencies, mode drift, hash mismatch, silent distributed-to-local
   fallback, stale fencing tokens, expired leases, malformed events, and lost
   readback fail closed.
9. JiuwenSwarm A2A is disabled and is never exposed as the public MIS boundary.
10. An intent token is effect authority, not transport authentication. Core and
    sidecar mutually authenticate using the existing pinned-IP, TLS
    hostname/certificate, redirect-deny, bounded-body, total-deadline gateway
    protections plus a rotated and revocable service credential. A stale
    credential or workspace/run scope mismatch is rejected before journal
    access.

Each effect authority is a Core-issued, purpose-bound, Ed25519-signed
`runtime-operation-intent/v1` envelope, not a bearer string invented by the
sidecar. Its exact payload binds workspace, runtime request, operation,
canonical payload hash, action hash, Approval/PreparedAction when applicable,
nonce hash, issued/expiry time, issuer key ID/epoch, and maximum fencing epoch.
The sidecar verifies the signature, purpose, current key/revocation state,
scope, expiry, payload hash, and unused nonce before claiming the journal row.
The raw nonce is never stored; its hash is unique within the workspace.

## Proposed bounded sidecar surface

No sidecar implementation currently exists. A future implementation MUST keep
the hardened control routes:

```text
GET  /v1/runtime/capabilities
POST /v1/runtime/start
POST /v1/runtime/{runtime_request_id}/interrupt
POST /v1/runtime/{runtime_request_id}/resume
POST /v1/runtime/{runtime_request_id}/cancel
POST /v1/runtime/{runtime_request_id}/reconcile
```

`start` MUST return promptly only after the start intent and worker identity are
durable. Control requests have a 30-second total bound and capability probing
has a 5-second bound. Every queue, stream, worker, socket, and subprocess has an
explicit capacity and deadline. Cancel may hard-stop a process group after a
bounded grace period, but Core reports the terminal state only after
reconcile/readback.

## Durable operation journal and fencing

A single mutable row with one intent token is insufficient. The sidecar MUST
use at least two durable relations:

```text
runtime_sessions
  workspace_id
  runtime_request_id
  request_hash
  upstream_session_id
  upstream_team_id
  active_fencing_epoch
  last_observed_sequence
  last_observed_state
  checkpoint_artifact_ref
  output_artifact_ref
  created_at
  updated_at

runtime_operation_intents
  workspace_id
  runtime_request_id
  operation
  intent_token_hash
  canonical_payload_hash
  status
  owner_id
  owner_lease_expires_at_db_clock
  fencing_epoch
  upstream_effect_id
  canonical_result_hash
  readback_hash
  error_code
  started_at
  completed_at
  created_at
  updated_at
```

`(workspace_id, runtime_request_id, operation, intent_token_hash)` is unique.
The same token with a different payload is a conflict. Lease acquisition uses
the database clock and atomically increments a monotonic fencing epoch. Every
upstream call, result, and journal commit carries that epoch; a stale owner
cannot persist a result after a new owner is elected. Status history is
append-only or Audit-anchored and cannot be reconstructed from the current row.

The upstream session ID is a keyed HMAC over workspace, runtime request, and
key epoch, encoded as an opaque bounded identifier. It is never caller supplied
or a public unkeyed hash, and collisions fail closed.

## Capability v2 and per-run attestation

The current Core validator accepts exactly six top-level fields for
`openjiuwen-gateway-capabilities/v1` and rejects extras. The flat capability
shape in an earlier draft of this document is therefore invalid. JiuwenSwarm
MUST remain unavailable until Core and sidecar are upgraded together to an
exact `openjiuwen-gateway-capabilities/v2` schema.

The no-argument global probe binds the installed stack and an exact map of
supported immutable profiles. Its exact top-level field set is:

```yaml
schema_version: openjiuwen-gateway-capabilities/v2
status: ready
runtime_contract_version: openjiuwen-runtime/v2
openjiuwen_version: "0.1.16"
jiuwenswarm:
  version: "0.2.3"
  release_tag: release_0.2.3
  tag_object: bd6f758f57aead3812a784a5b5ea60b6bbfe73c9
  source_commit: 048945398cc10d10626f6593085c33413af5421e
  wheel_sha256: b0bb02b030e66a5a12c492ff5a06e91c0f9e207d49dce93bcc174a76916c3430
runtime_stack:
  python_version: exact-runtime-value
  dependency_lock_sha256: required
  base_image_digest: required
  native_stack_hash: required
  sidecar_binary_hash: required
  sidecar_build_attestation_hash: required
  runtime_stack_hash: required
supported_profiles:
  <profile_id>:
    profile_hash: required
    team_manifest_hash: required
    skill_bundle_hash: required
    policy_hash: required
capabilities:
  start_intent_token: true
  start_reconcile: true
  interrupt_intent_token: true
  interrupt_reconcile: true
  resume_intent_token: true
  resume_reconcile: true
  cancel_intent_token: true
  cancel_reconcile: true
  stack_attestation: true
  profile_attestation: true
  a2a_enabled: false
read_only_probe: true
```

Missing, duplicate, or extra fields are rejected at every object level. Core
verifies `sidecar_build_attestation_hash` against the governed release manifest,
reads back the measured stack, and signs that immutable document into a Core
Artifact. There is no circular requirement for the sidecar to predeclare the
future Core Artifact ID.

A start request uses a new RuntimeRequest contract that includes
`runtime_stack_hash`, `profile_hash`, `team_manifest_hash`,
`skill_bundle_hash`, `policy_hash`, and the resulting Core stack-attestation
Artifact ID/hash. The selected `profile_id` MUST exist in
`supported_profiles`; start and every reconcile/readback MUST echo and bind the
same five content hashes. The global probe alone never proves which profile a
run used.

The v2 Core health path MUST verify the measured stack and Core-signed
stack-attestation Artifact instead of requiring the Core process to have the
third-party distribution locally installed. The existing local
`openjiuwen==0.1.16` probe remains the v1 behavior for the existing adapter.
Migration is provider-scoped: install v2 schemas and verifier, keep JiuwenSwarm
disabled, verify dual-read, then enable the v2 profile. Rollback disables
JiuwenSwarm and restores v1 health behavior; it never interprets a v2 document
as v1.

Python 3.14, prerelease/develop identities, mutable VCS dependencies, profile
drift, and any stack hash mismatch are unsupported and fail closed.

## Canonical hashing contract

All JiuwenSwarm v1 hashes use `mis-canonical-json/v1`:

- parse UTF-8 with duplicate-key rejection before schema validation;
- require the exact schema field set and NFC-normalized strings;
- permit integers only for numeric JSON values; money and fractional budgets
  are normalized decimal strings; floats, NaN, and infinities are rejected;
- sort object keys by Unicode code point, preserve array order, emit no
  insignificant whitespace, and encode as UTF-8; and
- hash `ASCII domain separator + NUL + canonical JSON bytes` with SHA-256.

Domain separators are distinct for stack, profile, team, skill, request,
operation intent, readback, effect result, and receipt. For example:

```text
domain: jiuwenswarm-intent/v1\0
json: {"operation":"start","runtime_request_id":"runreq_example","workspace_id":"ws_example"}
sha256: d303ae604b0e6e18c8042b6fcf228627465ee63da9cb912480a9f78389292801
```

The implementation plan MUST add machine-readable schemas and positive/negative
test vectors. Any parser or platform that disagrees with a vector is
incompatible; it does not normalize the mismatch at runtime.

## Core-signed runtime receipt v3

A signed stack attestation proves software identity but not an execution
effect. Each `runtime-receipt/v3` MUST be a purpose-bound Core-issued Ed25519
envelope whose signed payload includes at least:

```text
schema_version and signature_purpose
runtime_receipt_id and runtime_request_id
workspace_id, project_id, template_id, profile_id, run_id, agent_id, team_id
canonical_request_hash, operation, intent_token_hash, action_hash
revision and previous_receipt_hash
runtime_stack_hash, profile_hash, team_manifest_hash, skill_bundle_hash, policy_hash
stack_attestation_artifact_id and stack_attestation_artifact_hash
observed_state, readback_hash, upstream_effect_id and fencing_epoch
input, checkpoint and output Artifact IDs plus content hashes
ToolCall, Approval, PreparedAction, runtime-event and Audit IDs
token counts, cost, latency, stable error code and timestamps
issuer_key_id, issuer_key_epoch and signature_algorithm
```

Core verifies current Approval/PreparedAction/Run authority under the write lock,
reads back the upstream effect and Artifacts, appends the Audit anchor, then
signs. The sidecar cannot issue this envelope. Verification uses an independent
exact production verifier and rejects field tamper, purpose substitution,
cross-workspace/run reuse, unknown key epoch, revoked key, broken chain, missing
Audit anchor, or a self-hash without a valid signature.

The final authority check, receipt-chain revision, Audit anchor, signed receipt
row, Artifact bindings, and transactional outbox event MUST commit in one Core
database transaction. Signature creation and all blocking verification remain
inside the same absolute operation deadline. If signing or the atomic commit
fails after an upstream effect, Core records no false terminal success and the
durable operation stays uncertain until readback/reconcile can issue the exact
same next revision.

The migration never forges v3 signatures for old rows. Existing v1/v2 receipts
remain read-only legacy records with their original integrity checker; their
self-hashes are not execution authority and do not prove an external effect.
All new JiuwenSwarm writes require v3. Rollback disables new writes and
preserves both chains and the additive migration receipt.

## Immutable teams, skills, and execution privacy

Each product profile freezes its exact role set and TeamSpec before execution:

- Research: 10 roles;
- Career: 7 roles; and
- Quant: 9 roles.

Team manifests and skill bundles are content addressed, copied into an isolated
run workspace, and verified before and after execution. Runtime discovery,
install, uninstall, publishing, skill evolution, updater activity, ambient MCP
tools, shared skill symlinks, and public channels are denied.

The worker runs as a non-privileged UID in a process group with a read-only root,
temporary HOME/workspace, bounded writable tmpfs, environment allowlist,
filesystem/process/CPU/memory/file-descriptor limits, disabled core dumps and
swap where the platform permits, and an exact egress allowlist. Base image,
OS packages, native libraries, system executables, accelerator drivers, CUDA
stack, and provider client are part of `runtime_stack_hash`.

The frozen configuration disables `team_observability`, prompt logging,
auto-recap, task memory, session/history persistence, telemetry, updater,
channels, crash dumps, and any raw-content log sink. Credentials are injected
to the worker only from short-lived, workspace/run/tool-scoped secret broker
references and are revoked on timeout or terminal state. Cleanup kills the
process group, revokes grants, removes the tmpfs, scans persistent mounts and
logs for forbidden content/secret markers, and records only counts and hashes.
A cleanup or scan failure keeps the runtime degraded/unavailable and blocks the
terminal success receipt.

Provider, model, endpoint, egress, tool allowlist, maximum turns, heartbeat,
idle deadline, total deadline, concurrency, token budget, and cost budget are
profile-owned values. A request cannot override them.

## Supply-chain acceptance

The GitHub asset digest identifies the Release asset; it does not prove that the
wheel is reproducibly derived from the tagged source. Internal acceptance MUST
reproduce the wheel from the exact source tree in a hermetic builder and match
its normalized contents, or otherwise independently prove source-to-wheel file
and metadata correspondence. A risk acceptance cannot satisfy this release
gate because unknown executable provenance is a security/data-integrity defect.
The accepted wheel is then signed into the internal Artifact store together
with source, build recipe, dependency locks, SBOM, licenses, advisories, base
image, native/GPU stack, and verifier receipts. If correspondence cannot be
proved, JiuwenSwarm remains unavailable.

## Internal acceptance gates

Internal implementation is not ready until all of the following pass on the
exact candidate commit:

1. Tag-object to source-commit to Release-target to wheel-digest/metadata and
   source-to-wheel reproducibility or independent correspondence proof; this
   security gate has no risk-acceptance bypass.
2. Exact URL and SHA-256 dependency closures for CPython 3.11, 3.12, and 3.13
   on Darwin arm64 and Linux x86_64, with SBOM, licenses, and advisories.
3. Coordinated capability v1-to-v2 migration, dual-read, rollback, local-probe
   replacement, exact profile map, and missing/extra/wrong/hash-drift rejects.
4. Default-deny worker configuration and isolation, including privacy cleanup,
   secret broker, updater/memory/observability/channel/A2A denial, and exact
   egress/resource limits.
5. Canonical schema and test vectors plus strict E2A byte, depth, count, path,
   secret, credential, workspace, and field limits.
6. Start, interrupt, resume, cancel, and reconcile idempotency, conflict,
   fencing, concurrency, stale-token, replay, expiry, revocation, terminal-Run,
   and out-of-order tests.
7. Core ToolCall/PreparedAction/Approval/Audit and Artifact input/checkpoint/
   output flows for `allow`, `ask`, and `deny`, including Approval-to-resume for
   all three frozen profiles.
8. Slow-header/body, never-ending stream, approval idle, total deadline, hard
   cancel, bounded queue, thread, subprocess, and worker-leak tests.
9. Kill/restart at every durable cut point across Core, sidecar, and worker;
   recovery must reconcile and must not repeat an uncertain effect.
10. Exact TeamSpec, role, policy, profile, skill-bundle, stack, receipt-signature,
    migration, rollback/restore, dual-Python MIS regression, secret scan, SBOM,
    independent review, and signed local receipt gates.

## External acceptance gates

After all internally performable gates and internal P0/P1/P2 are zero, these
gates still require real governed resources and cannot be replaced with mocks:

- install and read back the exact internally accepted wheel, OS/native/GPU
  stack, and dependency closure in the target environment;
- real provider/model credentials, TLS endpoint, egress, token/cost budgets,
  and provider receipts;
- target-environment worker preemption, network interruption, checkpoint, and
  recovery readbacks;
- Research GPU/long-job execution, the official Career simulator, and official
  Quant universe/data/backtest receipts; and
- authorized deployment, GitHub, release-signing, and canonical-state writes.

Current runtime health MUST remain `unavailable`; runtime health values are only
`ready`, `degraded`, or `unavailable`. `BLOCKED_EXTERNALLY` is a final release
state, not runtime health, and it is permitted only after internal work and
P0/P1/P2 are zero. The current product is therefore `NOT_RELEASED`, not
`COMPLETE` and not yet `BLOCKED_EXTERNALLY`.

## Official source evidence

- Release: <https://github.com/openJiuwen-ai/jiuwenswarm/releases/tag/release_0.2.3>
- Source commit: <https://github.com/openJiuwen-ai/jiuwenswarm/commit/048945398cc10d10626f6593085c33413af5421e>
- Package metadata: <https://github.com/openJiuwen-ai/jiuwenswarm/blob/048945398cc10d10626f6593085c33413af5421e/pyproject.toml>
- Team design: <https://github.com/openJiuwen-ai/jiuwenswarm/blob/048945398cc10d10626f6593085c33413af5421e/jiuwenswarm/agents/swarm/DESIGN.md>
- Team manager: <https://github.com/openJiuwen-ai/jiuwenswarm/blob/048945398cc10d10626f6593085c33413af5421e/jiuwenswarm/agents/harness/team/team_manager.py>
- Skill provider: <https://github.com/openJiuwen-ai/jiuwenswarm/blob/048945398cc10d10626f6593085c33413af5421e/jiuwenswarm/agents/swarm/providers/skills.py>
- A2A adapter: <https://github.com/openJiuwen-ai/jiuwenswarm/blob/048945398cc10d10626f6593085c33413af5421e/jiuwenswarm/gateway/channel_manager/protocol/a2a/a2a_connect.py>
- E2A models: <https://github.com/openJiuwen-ai/jiuwenswarm/blob/048945398cc10d10626f6593085c33413af5421e/jiuwenswarm/common/e2a/models.py>
