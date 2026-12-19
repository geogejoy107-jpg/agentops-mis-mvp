# Research Lab final-pack gap matrix

Current candidate state: **NOT_RELEASED**; `canonical=false`.

Attempt-log read mount: `MOUNTED`.

Authoritative input: `AgentOps_MIS_Final_Production_4_Conversation_Pack_2026-08-09.zip`
(`sha256:f0b39687e21157b01d93c22c9820728c9a8a450d94f8ee22ffbc485decdd813b`).

This matrix separates verified local implementation from production composition
and external acceptance. A reference contract or mock test is never counted as
a mounted or externally accepted capability.

Exact attempt-log observation is mounted. Advanced write mount:
`CONFIGURATION_DEPENDENT`; the mounted settings and health reads are
authoritative and expose the exact `mounted_write_operations` inventory.

The Research lane is not external-only. Exact candidate `1caf25539...` was
rejected for SQLite deadline overrun, Crossref timeout misclassification, and
fixed OpenSSL subprocess timeouts. Plan `plan_3a3561b8ccc3188a` must establish
one absolute deadline across SQLite, network, signature, and replay work before
independent review can admit a successor.

| Capability | Current evidence | State | Next gate |
|---|---|---|---|
| Deadline and timeout contract | Exact candidate `1caf25539...` exceeded the SQLite deadline, misclassified a Crossref timeout, and used fixed OpenSSL subprocess timeouts | `INTERNAL_REMEDIATION_REQUIRED` | Execute `plan_3a3561b8ccc3188a`, prove one absolute deadline across SQLite/network/signature/replay, and independently review the successor |
| Research HTTP/AppShell, project and experiment CRUD | Authenticated Core references, signed read/write paths and browser coverage | mounted | Keep cross-template and lifecycle regression green |
| Advanced Research operations | Complete handlers exist for the declared operation set, but production composition selects only those whose authority and dependencies are present | `CONFIGURATION_DEPENDENT` | Use settings/health `mounted_write_operations` readback; never infer a fixed count from source declarations |
| `attempts/execute` | Hardened pinned Gateway client; exact capability probe; atomic signed immutable Core launch snapshot before first effect; single-dispatch/readback contract; independent dispatch-envelope verification; atomic Attempt/Trial/history/outbox/PA/authorization commit; post-effect live-authority drift acceptance | conditional mount | Provision protected durable Gateway producer and independent trusted key epoch, then verify the operation appears in `mounted_write_operations` and run real restart/reconcile acceptance |
| `runtime/dispatch` | Frozen five-field handler; `compute.remote` permission; event/Artifact/team-step-derived request; Approval/PreparedAction consumption; signed immutable start snapshot; reconcile/attestation and false-success protection | conditional mount; external acceptance pending | Configure complete runtime authority/provider prerequisites, verify settings/health inventory, then run a real pinned openJiuwen workflow |
| `runtime/resume` | Frozen five-field handler; authenticated CoreRefs binding; atomic authority consumption; signed snapshot; reconcile-only/attested replay; completed output seal and domain/outbox finalization | conditional mount; external acceptance pending | Configure the governed runtime composition, verify settings/health inventory and run real checkpoint/restart acceptance |
| Research structured outputs | Ten closed role schemas; bounded strict-UTF-8 JSON validation; signed completed-output Artifact binding; atomic domain/history/idempotency/outbox finalization and exact replay | consumers implemented; effective presence is configuration-dependent | Real pinned provider workflow; verify the relevant runtime consumers in `mounted_write_operations`; historical completed lifecycle receipts without an output seal remain fail closed and are never backfilled |
| Quant structured outputs | Nine closed role schemas plus real Runtime service composition test | implemented locally | Real pinned provider/data acceptance remains separate |
| Research CLI | `agentops template research-lab read|execute` delegates to the authenticated HTTP API; caller authority fields and unsafe input files are refused | mounted client contract | Retain parity as operations are mounted |
| Literature search | Bounded Crossref projection, Core Artifact materialization and signed exact replay | conditional mount | Configure the required receipt purpose/connector and verify `literature/search` in settings/health before external read acceptance |
| Migration apply/restore | Signed immutable backup, atomic apply and append-only restore with exact replay | conditional mount | Configure all migration receipt purposes, verify both operations in settings/health and run cross-version installed-product acceptance |
| Local cancellation | Durable approved cancel intent; no signal or terminal claim | mounted intent only | Protected supervisor signal producer and terminal evidence |
| Local/SSH/Slurm execution | Executors, protected Gateway transport/composition and consumer contracts exist, but no real producer/target is configured here | unavailable in this environment | Real targets, secrets by reference, host/scheduler identity and durable supervisor/Gateway |
| Real openJiuwen | Version/capability probing, numeric peer pin, proxy/DNS bypass, hostname/SNI/certificate validation and reconcile-only ambiguous-interrupt behavior exist, but rejected candidate `1caf25539...` did not prove the required one-absolute-deadline contract | internal remediation required; credentialed gateway also unavailable | Close `plan_3a3561b8ccc3188a` first, then configure the protected gateway and run a claim-bearing real workflow |
| Long task, disconnect, Worker restart, checkpoint/resume, transfer and Claim Gate | No claim-bearing external receipts | not run externally | Execute final-pack acceptance workload with real resources |
| Release/Canonical state | Candidate documentation and local commits only | `NOT_RELEASED`; `canonical=false` | Human review, exact-head dual acceptance and authorized PR/merge/release |

## Authorization-separated lane

The following are intentionally not performed by the implementation lane:

- obtaining or repurposing SSH, GPU, scheduler, openJiuwen or production secrets;
- provisioning an independently keyed Gateway/supervisor or changing trust-store epochs;
- Human Approval decisions or use of a Human-only MIS session;
- pushing branches, opening or merging PRs, promotion, publication or release.

Those actions require explicit authority and claim-bearing readback. Their
absence does not justify mocks, local private keys, or fallback-success routing.

## Conditional production mounts

Production composition is capability-specific:

- `runtime/dispatch` requires its dispatch-authorization receipt purpose and
  the governed runtime provider composition; runtime resume also requires the
  complete runtime receipt/output authority set;
- `literature/search` requires the literature-search Artifact receipt purpose
  and bounded Crossref connector;
- `migration/apply` and `migration/restore` require the complete migration
  receipt-purpose set;
- `attempts/execute` requires its complete Core purpose set plus a valid bounded
  Gateway URL/token/IP, exact capability probe, pinned signer ID/fingerprint and
  an authorized independent non-revoked dispatch key.

The signed attempt-execution snapshot binds the exact HTTPS origin hash,
Gateway audience and signer epoch; recovery reads by request hash before any
same-idempotency resubmit. Missing or inconsistent configuration leaves the
corresponding handler absent and preserves truthful 503 behavior. Settings and
health `mounted_write_operations` readback is authoritative for every effective
mount.
