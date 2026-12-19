# Research Lab Template 1.0.0 Candidate

> Status: **HISTORICAL_COMPONENT_CANDIDATE / NOT_RELEASED**. These notes retain
> component-candidate design and test history; they are not current mounted-
> capability or release authority. Current authority is
> `docs/templates/platform/EXACT_RELEASE_ACCEPTANCE_MATRIX_V1.md`; current
> Research blockers are recorded in `docs/templates/platform/DEFECT_LEDGER_V1.md`
> under `CUR-C1-001`; current priority is
> `docs/templates/platform/DECISIONS_AND_BACKLOG_V1.md`.

Introduces a Core-backed production Research domain with immutable protocols,
Trial/JobAttempt separation, Local/SSH/Slurm contracts, framework-neutral and
PyTorch checkpoints, event-driven openJiuwen team registration, verified
literature, Evidence graph/Claim Gate, reproducibility and Research Receipt
exports, migration, two product profiles and complete API/UI extension
declarations.

The candidate now uses cryptographic, revocable Core receipt verification with
exact per-record, execution, runtime, migration, citation and export bindings;
strict scheduler-state parsing; signed private SSH target registration;
restart-safe migration coordination; and individual registration of 41 API
method/path declarations. The runtime dependency is exactly pinned to 0.1.16.

Production trust now uses C0's Ed25519 public-key-only opaque verifier; HMAC and
domain-side signing were removed. Strict SDK registration mounts only 16
template-owned domain objects, uses `research_lab.memory_policy.default`, and
registers exactly the 41 manifest-declared routes. SSH execution fsyncs a
launch fence before launch and cannot start a second process after the
fence/launch/receipt crash windows.

Core also includes a fail-closed consumer contract for independently signed
Local supervisor terminal envelopes. It immutably binds supervisor identity,
key epoch and capability before launcher release, stores the full envelope and
verification evidence in an append-only ledger, and prevents a bound execution
from falling back to the ordinary terminal path. This is not durable
supervision: no protected producer or key custody is configured, and Worker
restart terminal supervision remains unavailable pending external acceptance.

The mounted Local cancellation path is now a fail-closed durable-intent
contract. An exact Human PreparedAction/Approval, signed Core Attempt history,
original launch authorization, execution compare-and-swap, consumed
authorization and outer operation receipt commit atomically. A dedicated
deny-by-default cancellation permission permits stop control of an existing
effect after Run blocking/failure/cancellation without reviving Run or Task.
It intentionally sends no process signal and does not report a cancelled
Attempt; dispatch and terminal proof remain duties of the unavailable
protected supervisor.

A conditionally mounted Attempt execution path now enforces a caller-safe
request, an HTTPS pinned Gateway origin, mount-time durability capability
readback, an independently pinned signer epoch, a signed immutable Core launch
snapshot and strict read-before-idempotent-resubmit recovery. The accepted
envelope binds that snapshot before one Core transaction advances Attempt/Trial
history, outbox, PreparedAction and execution-authorization accounting. It
remains unavailable in this environment because no protected Gateway producer
or independent key custody is configured; truthful 503 is preserved.

The local runtime foundation now binds exact output schemas into request hashes
and receipts and persists start/resume intents so ambiguous provider calls are
reconcile-only. Core reconstructs every v2 request/receipt hash from the same
database under a reserved writer transaction, verifies the complete append
chain, and stores an immutable signed attestation whose timestamp is bound to
the persisted runtime receipt. Research defines ten closed role schemas and a
bounded strict-UTF-8 JSON byte validator. The validator is not yet a product
claim by itself. These changes do not satisfy the real openJiuwen acceptance
gate.

Completed dispatch receipts now also require a distinct Core-signed output
attestation over the real Artifact bytes, content hash/size, Core reference
graph, Artifact/ingestion times, role, frozen schema and structured-output hash.
The output consumer revalidates that signature and its canonical Audit chain,
then atomically appends the standard domain record/history/idempotency and
outbox evidence plus an aggregate receipt. Existing lifecycle attestations are
not silently upgraded from current Artifact rows: a historical completed row
without the output signature remains unreadable. This closed the candidate's
local dispatch-output integrity path. In that conditional candidate
composition, `runtime/resume` was described as mounted with a frozen
five-field request, authenticated Core reference binding, an immutable signed
authorization-consumption snapshot, and three-way recovery: attested replay,
reconcile-only consumed intent, or current first use. The handler reports
verified in-progress states as HTTP 202 with a deterministic next reconcile
idempotency key; same-key retries remain exact cached replays, while the next
key advances token-bound reconciliation without repeating provider resume.
Verified failed or cancelled states return 503. The same conditional
composition described `runtime/dispatch` as mounted locally with a frozen
five-field request and the `compute.remote`
permission. Its request is derived from one immutable Core outbox event,
verified input Artifact, frozen Research team step and Run-owned Agent; callers
cannot select provider, model, role, policy or schema. The runtime writer
transaction signs the exact request/start-token/permission/Approval/
PreparedAction snapshot and consumes the action before the provider boundary.
Nonterminal provider acceptance remains reconcileable with the same start
token. Continuations require an exact signed Core operation receipt plus Audit
anchor; unsigned committed-looking rows fail closed before provider I/O.
Recovery after Project/Run or permission drift can only reconcile or read an
already attested result, and a signed dispatch snapshot can authorize the exact
late output/domain/outbox finalization without reopening provider start.
In-flight states return 202 with a deterministic continuation key. Verified
failed/cancelled states return 503; degraded returns 503 with the signed next
reconcile key so the accepted start is not orphaned. No real provider/checkpoint
acceptance is claimed.

Those mount statements are not the current default capability truth. Advanced
Research writes are configuration-dependent; without injected protected
capabilities the current composition mounts only `budgets/evaluate`. Current
mounted-write readback must come from the runtime settings/health authority,
not from these historical release notes.

The Research production composition now builds C0's exported
`TrustedCoreReceiptVerifier`, constructs the exported
`TemplateEntrypointRegistry`, registers fixed process-startup handlers and
executes the real C0 manifest mount. C0 tests consume immutable `git archive`
source from implementation commit `aa667fcc012a5eed4a6e823741d8867f750417a1`;
the distinct contract base remains `1bce8f9e0312df9a29635a6988b62cd297b1ab14`.

This historical build is Candidate and `canonical=false`. Current internal
`CUR-C1-001` remediation remains open. Release-level real openJiuwen,
SSH GPU, restart/disconnect, checkpoint/resume, transfer and Claim receipts are
not available in this environment. Slurm remains required if the selected
target infrastructure uses it. The overall project therefore remains
`NOT_RELEASED`; these external gates do not waive the internal blocker.
