# Research Lab API, CLI and UI contract

Current candidate state: **NOT_RELEASED**; `canonical=false`.

Attempt-log read mount: `MOUNTED`.

API version: `template-platform-api/v1`

Route prefix: `/api/v1/templates/research_lab`

UI prefix: `/solutions/research_lab/`

The manifest registers concrete method/path contracts for all Research read
models plus project and experiment creation. Controllers receive shared-auth Core references and call
the domain service; authorization is inherited from MIS Core and domain code
never authenticates identities itself. Stable domain errors use the
`research.*` namespace.

Collection and deep-link handlers are implemented for Experiment, Trial,
JobAttempt, logs, metrics and Checkpoints. The React extension resolves the
governed record ID from `?id=` and percent-encodes it before calling the typed
route. Missing IDs fall back to the collection rather than manufacturing a
detail record.

The Research domain package declares a standalone parser with:

- `python3 -m templates.research_lab.cli validate-manifest`
- `python3 -m templates.research_lab.cli migration-dry-run <records.json>`
- `python3 -m templates.research_lab.cli checkpoint-validate <checkpoint>`
- `python3 -m templates.research_lab.cli api-contracts`
- `python3 -m templates.research_lab.cli bdci-build <spec.json>`
- `python3 -m templates.research_lab.cli operation <name> <refs.json> <body.json>`

Standalone domain parser: `NOT_SHIPPED_AS_AGENTOPS_SUBCOMMAND`.

Shared CLI mount: `MOUNTED` for exactly `read` and `execute`. These two
authenticated HTTP client commands are distinct from the six domain parser
declarations above.

Domain verification command:

```text
python3.11 -m unittest discover -s tests/templates/research_lab -t . -p 'test_*.py'
```

The domain package supplies `templates/research_lab/ui/ResearchLabExtension.tsx`.
After C0 satisfies `C0_INTEGRATION_CHANGE_REQUEST.md`, its 18 deep-linkable
surfaces call the typed API with same-origin credentials and
render loading, empty, ready, degraded, error/recovery and permission-denied
states. Project and Experiment forms POST to the API rather than mutating local
state. INT-002 mounts the shared HTTP/AppShell surface and bounded signed reads
for settings, approvals, candidate memory and degraded runtime health. Project
and experiment CRUD write paths execute through ResearchService/Core.
Authenticated Playwright verifies Research UI diagnostics; the expected health
request is 503/degraded. Exact attempt-log observation is mounted.

Advanced write mount: `CONFIGURATION_DEPENDENT`. The authoritative inventory is
the `mounted_write_operations` field returned by the mounted settings and
health reads; documentation does not substitute a fixed handler count. Runtime
dispatch/resume, literature search, migration apply/restore and
`attempts/execute` are present only when their complete purpose, authority,
provider and trust configuration is composed. The local BDCI export materializes a
checksummed package from Core-owned Artifact content and evidence, but returns
`published=false` and `submission_performed=false`; it does not submit
externally or establish full product readiness. When mounted, the migration
apply/restore pair uses signed Core backup, PA-gated atomic apply,
collision-safe bindings and non-destructive archive restore. An unconfigured
operation stays truthful 503. The shipped `agentops template research-lab
read|execute` command
delegates to the same authenticated HTTP routes, refuses caller-supplied Core
authority fields, and reads operation bodies from bounded regular non-symlink
JSON files. Real runtime and lifecycle-isolation gates remain open. All 41
method/path contracts are registered individually through the SDK, but partial
mounting does not establish governed product availability.

The conditionally mounted `POST /attempts/execute` path now has a production
Gateway client, governed execution contract and Core accounting transaction.
Its caller-controlled body
cannot select a command, environment, executor or target; an injected execution
gateway must derive those values from Core authority, durably read back the
single dispatch, and return an independently signed dispatch envelope. Core
then verifies that envelope and atomically advances Attempt/Trial history,
outbox, PreparedAction and execution authorization state. Before the external
effect, Core atomically consumes the exact Approval/PreparedAction and stores an
append-only signed launch snapshot containing exact Attempt/Trial versions,
target policy, admission and authorization hashes. After acceptance, live
Approval expiry, Run state or target-policy drift cannot orphan the real job;
domain lifecycle CAS and signed snapshot/dispatch integrity still fail closed.
Absent the operator-provisioned protected producer, trusted independent signer
epoch and exact capability probe, HTTP composition omits this handler and
retains truthful 503.

Runtime start has a configuration-dependent governed crash-recovery path:
deterministic output
schema and schema-version bindings are part of the request hash and receipt,
and a durable owner-lease intent makes any post-dispatch ambiguity
reconcile-only. Research and Quant coordinators validate the exact role schema
returned by the runtime. `runtime/dispatch` derives its authority from Core
event, Artifact, team, Run, permission, Approval and PreparedAction state,
atomically consumes and signs that authority with the start intent, then
returns explicit lifecycle claims. Only a committed continuation key may
reconcile an accepted/uncertain/degraded start; Core verifies the exact prior
operation request, signed result and Audit anchor before any provider call.
Degraded dispatch remains HTTP 503/false-success-omitted but carries its signed
next reconcile key. A consumed dispatch snapshot also permits exact late output
verification and one atomic domain/outbox commit after Project/Run status drift;
no recovery path repeats provider start.
Resume uses the same no-redispatch rule. Settings and health expose whether
`runtime/dispatch` and `runtime/resume` are actually present in
`mounted_write_operations`; real pinned openJiuwen external acceptance remains
unavailable and is not inferred from local tests.

The Core has a fail-closed consumer contract for an independently signed
`research.local-supervisor-terminal.v1` envelope. It requires a pre-release,
immutable binding to an independently keyed supervisor epoch plus exact
execution, authorization, process, output-inode and log readback before
atomically closing an execution. The full envelope and verifier evidence are
stored in a dedicated append-only Core provenance ledger. No
durable supervisor daemon is configured yet: health reports
`durable_supervisor_available=false` and
`worker_restart_terminal_supervision_verified=false`. An unsigned sidecar,
expired lease, missing PID or identity-only reclaim cannot produce terminal
evidence.

When its receipt purpose and connector are configured, `POST
/literature/search` is a bounded public Crossref metadata read followed
by Core-owned Artifact materialization. A transient Crossref response returns
HTTP 429 with `error.code=research.crossref_backoff` and a bounded
`retry_after_seconds`; the server does not retry behind the caller. Successful
responses carry an outer signed operation receipt whose payload binds the
nested `artifact_receipt_hash`, `artifact_audit_id`, and
`artifact_receipt_authority`. Exact committed replay verifies canonical stored
JSON, signature/key epoch, both Audit ledgers, the stored operation result, and
the underlying Artifact/authority readback before returning; it never re-fetches
Crossref. Any drift fails closed.

`POST /attempts/cancel` records one Human-approved, exact-scope Local cancel
intent atomically with its PreparedAction consumption and signed operation
receipt. It uses a dedicated deny-by-default stop-control permission so an
already-running effect can still be stopped after its Run becomes blocked,
failed or canceled, without reviving the Run or Task. The handler verifies the
signed Core `JobAttempt` history and original execution authorization, then
moves only `running|unknown` execution state to `cancel_requested`. It starts
no process, dispatches no signal, does not change the domain Attempt to
`cancelled`, and returns `cancellation_confirmed=false`. Health reports
`durable_cancel_intent=ready` separately from
`cancel_signal_dispatch=unavailable`.

UI actions use shared MIS approval semantics:

```text
prepare -> Core PreparedAction -> Core Approval -> execute once -> readback -> receipt
```
