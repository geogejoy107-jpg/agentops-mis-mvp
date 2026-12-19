# Research external acceptance gates

Current candidate state: **NOT_RELEASED**; `canonical=false`.

Attempt-log read mount: `MOUNTED`.

Status as of 2026-08-12: credentialed external Research execution resources are
unavailable, but the overall Research lane is not classified as externally
blocked alone. Exact candidate `1caf25539...` was rejected for SQLite deadline
overrun, Crossref timeout misclassification, and fixed OpenSSL subprocess
timeouts; internal plan `plan_3a3561b8ccc3188a` must close and receive
independent review before external acceptance is eligible. Public Crossref does
not require a product credential, but its
governed handler is mounted only when the required receipt purpose and
connector are composed. INT-002 mounts bounded signed reads plus
project/experiment CRUD through ResearchService/Core, including exact attempt
logs.

Advanced write mount: `CONFIGURATION_DEPENDENT`. Settings and health are the
authoritative readback and publish the exact `mounted_write_operations` list;
runtime, literature, migration and `attempts/execute` availability must be read
from that inventory rather than a fixed documentation count. Internal
implementation and reference tests continue independently. A mounted
`attempts/reconcile` path is limited
to one authenticated-scope expired Local execution, starts no process, sends no
signal, and reports live identity reclaim as `supervision_deferred`; it does not
satisfy the long-running restart gate below. Core now has a contract-only
consumer for an independently signed supervisor terminal envelope. A
supervisor identity/key epoch must be immutably bound before launcher release,
the full envelope and verifier evidence are append-only, and a bound execution
cannot use the legacy terminal path. No protected producer, isolated key
custody, or independently running supervisor service is configured; a same-UID
sidecar is explicitly untrusted and this contract does not satisfy the gate.
The mounted `attempts/cancel` path persists a separately approved Local cancel
intent and consumes its exact PreparedAction in the same SQLite transaction as
the operation receipt. Its deny-by-default stop-control permission remains
usable when a Run is blocked, failed or canceled, but does not revive Run/Task
state. It sends no signal and does not claim the Attempt or execution is
cancelled. Terminal cancellation remains unverified until the unavailable
protected supervisor dispatches the signal and returns bound terminal evidence.
When all migration receipt purposes are configured, `migration/apply` and
`migration/restore` are local-only Core transactions. Apply first validates,
but does not consume, its exact
PreparedAction/Approval before committing an immutable signed legacy snapshot;
it then atomically consumes that action with collision-safe v1 records, history,
outbox, bindings and readback. Restore uses a separate approval, refuses any
post-apply revision, appends archived revisions and never deletes history.
The `attempts/execute` path now includes a hardened pinned Gateway client,
read-only producer capability probe, operator-pinned independent signer epoch,
an append-only signed Core launch snapshot before any side effect, and a locally
tested Core consumer for one durably observed independently signed dispatch.
No protected gateway producer or separately controlled execution key is
configured here. It therefore remains unmounted in this environment and cannot
satisfy an external execution gate. Runtime dispatch/resume crash recovery and
exact structured-output schema binding are implemented local capabilities whose
HTTP mounts depend on the governed runtime composition. Dispatch
atomically consumes a signed Core authorization snapshot and is reconcile-only
after first use, including after live Project/Run/permission drift. These facts
still do not make the openJiuwen gate available without the real pinned runtime
and credentialed acceptance evidence.

| Gate | Current state | Required receipt |
|---|---|---|
| openJiuwen Research Agent workflow | NOT_AVAILABLE | pinned upstream version, structured flow and MIS-linked runtime receipt |
| Real SSH GPU target | NOT_AVAILABLE | authorized secret references, host-key and compute-target snapshot receipt |
| Long-running task | NOT_RUN | heartbeat plus actual worker restart and readback |
| Disconnect/preemption | NOT_RUN | remote/scheduler reconcile receipt without duplicate execution |
| Checkpoint/resume | NOT_RUN_EXTERNALLY | real PyTorch checkpoint hash, compatibility and resumed attempt receipt |
| Metric/Artifact transfer | NOT_RUN_EXTERNALLY | log cursor, transfer checksum, Core Artifact IDs and readback |
| Real Claim Gate | NOT_RUN_EXTERNALLY | complete multi-seed evidence graph and independent reviewer Evaluation |
| Slurm | BOUNDARY_UNKNOWN | real Slurm receipt if target uses it, otherwise approved exclusion ADR |

Fixtures and local tests are labeled reference-only and cannot satisfy these
gates. No GPU/SSH credentials were requested, read or written by C1.
