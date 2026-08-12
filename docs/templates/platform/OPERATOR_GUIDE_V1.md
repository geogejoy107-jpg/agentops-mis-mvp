# Template Platform v1 Operator Guide

Status: candidate, canonical=false.

## Readiness

Run `agentops template health`, `agentops template runtime-health`, `agentops
template metrics` and `agentops template audit`. Platform
health and runtime health are separate: a ready registry does not mean the
pinned openJiuwen provider is available. Any missing dependency, incompatible
Python, version mismatch or missing provider must remain `unavailable`.

Machine clients require `templates:read` for reads and `templates:write` for
writes. Human browser sessions inherit existing Core CSRF/session protection.
Do not put an Agent Gateway key in command history, committed files or browser
configuration.

## Install or upgrade

1. Register a manifest/profile from a reviewed local JSON file.
2. For upgrade, run `agentops template migration-dry-run` and verify every
   migration ID, checksum, source/target version and reversibility flag.
3. Run `agentops template prepare` with the exact Core Run and Audit IDs.
4. Request a Core Approval using the returned subject type, operation ID and
   action hash, and create the exact Core PreparedAction described by
   `prepared_action_requirement`. Never reuse either record for a changed preview.
5. Run `agentops template bind-approval`, then `agentops template execute` with
   the same Run/Audit and any exact-run Artifact IDs.
6. Read the lifecycle receipt, migration plan and installation. Completion
   requires matching readback and receipt hashes.

## Failure and restore

An upgrade/rollback/uninstall backup is committed before the mutable lifecycle
transaction. If execution fails, inspect the operation error and checksum-verify
the backup with `agentops template migration-backup`. Use `agentops template
restore` only with the original approved action hash, Run and Audit. Restore is
single-use. Do not retry an external side effect merely because a client timed
out; read back the operation/receipt first.

## Runtime

`agentops template runtime-start` requires an active installation, exact Core
Run/Agent membership, a same-Run Artifact input and the policy hash returned by
the governed caller. High-risk tool execution pauses at `runtime-wait-approval`.
Resume only after Core Approval plus PreparedAction exist for the exact action
hash and runtime request. Reconcile before retrying after transport failure.

## Recovery boundaries

- openJiuwen dependency/provider unavailable: configure the pinned environment,
  then rerun health and real-provider acceptance.
- External GPU, Slurm, official simulator/data or deployment credential absent:
  leave the corresponding domain claim blocked externally; continue safe local
  verification.
- Dead letters: inspect reason and payload hashes, correct the consumer, then
  replay with a new idempotency key.
- No production release, merge, tag or deployment is implied by these commands.
