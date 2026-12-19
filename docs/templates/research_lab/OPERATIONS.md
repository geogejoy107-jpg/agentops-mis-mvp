# Research Lab operator guide

## Configuration and secrets

SSH credentials are references such as `vault://...`, `keychain://...` or
`mis-secret://...`; plaintext credentials are rejected. Known-host files are
required and strict host verification cannot be disabled. Dataset, code and
environment inputs must be pinned before protocol freeze.

`attempts/execute` is fail-closed and conditionally mounted. A production
deployment must set all of:

- `AGENTOPS_RESEARCH_EXECUTION_GATEWAY_URL`
- `AGENTOPS_RESEARCH_EXECUTION_GATEWAY_TOKEN`
- `AGENTOPS_RESEARCH_EXECUTION_GATEWAY_PINNED_IP` for an HTTPS hostname
- `AGENTOPS_RESEARCH_EXECUTION_GATEWAY_SIGNER_KEY_ID`
- `AGENTOPS_RESEARCH_EXECUTION_GATEWAY_SIGNER_FINGERPRINT_SHA256`

The signer must be an independent, non-revoked Ed25519 key in the Core trust
store with purpose `research.execution-dispatch.v1`; the Core key separately
needs `research.attempt-dispatch-authorization.v1`. Production composition
requires HTTPS; literal-loopback HTTP exists only on the low-level client for
local test harnesses. HTTPS uses the pinned numeric address while retaining
hostname/SNI and certificate verification. Tokens belong in the process secret
environment and must never be written to configuration, receipts or logs.
Missing or inconsistent settings, trust binding, or mount-time capability
readback leave the handler unmounted.

Gateway recovery is read-before-resubmit. If the bound Gateway has a durable
record, Core reconciles it and never sends another POST. If the Gateway reports
the request hash absent, recovery may resubmit only the already stored signed
launch document to the same HTTPS origin/audience/signer epoch with the same
provider idempotency token. It never creates fresh launch authority during
recovery. A producer must implement atomic durable idempotency on that token;
otherwise it does not satisfy the production contract.

## Health and alerts

Use template health/readiness, runtime health and queue health through the
shared platform. `unavailable`, `degraded`, stale heartbeat,
`remote_unknown`, preemption and checkpoint incompatibility are explicit
states. Alerts should fire for stale heartbeat, budget exhaustion, DLQ events,
remote uncertainty, corrupt checkpoints and failed Artifact verification.

## Recovery

1. Pause new attempts for the affected Trial.
2. Reconcile the existing PID, remote wrapper marker or scheduler job ID.
3. Read logs using the retained cursor and verify transferred Artifact hashes.
4. Discover the latest compatible checkpoint by protocol hash and code commit.
5. Prepare a resume action and obtain Core Approval when policy requires it.
6. Execute once, read back the running attempt and retain its receipt.

Never retry a remote-unknown attempt automatically; it could duplicate GPU
work. Corrupt and legacy-pickle checkpoints fail closed. Legacy pickle
conversion requires a separately approved sandbox workflow.

## Upgrade, rollback and archive

Run migration dry-run, create a shared backup receipt, approve the exact action
hash, migrate once and compare source/target identities. Rollback archives new
v1 records and restores the shared backup; it does not silently delete
history. Uninstall also archives records so old Research Receipts remain
readable.
