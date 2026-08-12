# Template Platform v1 Architecture

Status: candidate, canonical=false.

Template Platform extends MIS Core; it does not replace Core authority. Workspace,
Project, Task, Plan, Run, Approval, PreparedAction, Artifact, Evaluation, Audit,
Evidence, Identity and Permission stay in Core tables. Template-owned SQLite tables
hold only registry packages, profiles, installations, lifecycle operations,
migration plans/backups, receipts, the transactional outbox/dead-letter queue and
redaction-safe runtime receipts.

## Write path

1. Validate the signed-or-explicitly-unsigned-candidate manifest against the
   frozen schema and namespace rules.
2. Resolve an exact compatible package and create a lifecycle preview. The
   preview binds workspace, actor, Run, Audit, installation revision and action
   hash, and returns the exact PreparedAction tuple.
3. For upgrade/rollback, persist a direct checksum-bound migration plan.
4. Read back an approved Core Approval and PreparedAction whose subject, hash,
   requester, action type, target, Run and workspace exactly match the preview.
5. Commit the backup independently, then apply the installation mutation,
   outbox events, Core PreparedAction consumption, readback and tamper-evident
   receipt atomically. Exact replay reads that receipt without repeating the
   side effect or consuming another authority.
6. A failed
   migration keeps its backup and may be restored once through the same approved
   action boundary.

## Runtime path

The openJiuwen adapter is pinned and fail-closed. Runtime start reads back the
Core Run, Agent, workspace membership, active installation, input Artifact and
permission-derived policy hash. Interrupt/checkpoint/resume state is durable.
Resume requires both Core Approval and PreparedAction readback and consumes the
action once. Only references, counts, cost, latency, state and hashes persist;
raw prompts, responses, secrets and credentials are rejected.

## Isolation and recovery

- All installations, lifecycle operations, runtime requests and API reads are
  workspace-scoped.
- Template IDs and extension IDs are schema-validated namespaces.
- Registry disable/archive cannot silently remove an active installation.
- Transactional outbox sequences are monotonic per workspace/Run and failed
  delivery enters an explicit replayable dead-letter flow.
- Uninstall archives installation history rather than deleting it.

The current candidate is not production-deployed and does not claim real
openJiuwen provider acceptance until the exact dependency and provider are
configured and real receipts are read back.
