# Deployment, Backup and Troubleshooting v1

## Deployment

Build with the exact lockfiles (`npm ci`, production build) and generate the CycloneDX SBOM. Run behind an HTTPS reverse proxy with request/concurrency/rate limits; do not expose the development `ThreadingHTTPServer` directly to the public internet. Configure human auth, machine token administration, a durable SQLite volume/backup policy and trusted external provider/verifier stores. Keep raw credentials in approved secret providers only.

Production configuration is fail closed:

- `AGENTOPS_DEPLOYMENT_MODE=production` disables unsigned manifests.
- `AGENTOPS_TEMPLATE_TRUST_STORE` must be an absolute, non-symlink, non-group/world-writable JSON trust store containing revocable Ed25519 public keys. Verified manifests also require all declarations to be registered in `DEFAULT_TEMPLATE_ENTRYPOINTS` by trusted startup code; manifest strings are never dynamically imported.
- `AGENTOPS_OPENJIUWEN_GATEWAY_URL` must be an HTTPS origin,
  `AGENTOPS_OPENJIUWEN_GATEWAY_PINNED_IP` must be one explicit routable numeric
  peer address, and `AGENTOPS_OPENJIUWEN_GATEWAY_TOKEN` comes from the
  deployment secret provider. Private/VPC addresses are supported; loopback,
  link-local, unspecified and multicast HTTPS pins are rejected. Local
  development may instead use literal loopback HTTP. Runtime traffic bypasses
  ambient proxies and DNS, while HTTPS still verifies the configured origin
  hostname through SNI and the certificate. Missing or invalid settings, an
  exact-version/capability mismatch, or a failed read-only probe make runtime
  health unavailable/degraded; they never produce a false success.
- `AGENTOPS_CORE_RECEIPT_TRUST_STORE` uses the same safe-file constraints and contains public keys with explicit `purposes`. Domain composition calls `build_core_receipt_verifier()` and receives only a verifier implementing `CoreReceiptVerifierPort`; no signing key or HMAC secret crosses into a domain.
  Before deploying this schema, authorize the active signing-key epoch for
  `research.runtime-receipt.v1`,
  `research.runtime-output-attestation.v1`,
  `research.runtime-resume-authorization.v1`,
  `research.runtime-resume-receipt.v1`,
  `research.domain-record-commit.v1`,
  `research.outbox-event-commit.v1`, and
  `research.runtime-output-commit.v1`. Research composition fails closed at
  startup when any required Research runtime purpose is missing. Existing completed
  lifecycle attestations without the new output attestation are deliberately
  not backfilled from mutable current Artifact rows; their outputs remain
  unavailable and must be reproduced by a newly governed execution.

The Core receipt envelope is `algorithm`, `key_id`, `purpose`, `payload_sha256`, and base64 `value`. Core signs canonical JSON `{ "purpose": ..., "payload": ... }`. Verification rechecks revocation, purpose, canonical payload hash, signature, and caller-provided exact bindings.

## Backup and restore

Before release, take a consistent encrypted database/filesystem backup and verify restore on another instance. Template upgrades create a checksum-bound snapshot before mutation. A failed approved migration can use its persisted single-use restore; successful version rollback must use a newly prepared/approved rollback plan. Preserve archived installation/receipt rows and Core audit/outbox evidence.

## Troubleshooting

- `runtime unavailable`: compare Python, exact openJiuwen version/hash, the
  numeric gateway pin, TLS hostname trust, and the exact read-only capability
  document. Start, interrupt, resume and cancel each require their durable
  intent-token/reconcile capability pair; do not bypass the gate or mark
  success.
- `approval invalid` or `action hash mismatch`: discard stale preview and prepare again; never edit IDs manually.
- `runtime resume unverified`: verify the exact latest v2 receipt/intent chain,
  the still-current Task/Plan/Run/Actor and Approval/PreparedAction bindings,
  and the authority expiry at its durable consumption time. A completed resume
  also requires one prior signed frozen-role binding plus a new lifecycle
  attestation, signed real-Artifact-byte seal, atomic domain/outbox commit and
  aggregate output commit in the same Core writer transaction.
- `idempotency conflict`: read the prior operation/request and decide whether the key was reused for different bytes.
- `dead_letter`: inspect safe reason/hash/correlation metadata, fix consumer/schema, then replay with a new key.
- migration failure: verify persisted backup/plan checksums and use the original Run/Audit/action hash for restore.
- permission denied: verify workspace identity and `templates:read`/`templates:write`; do not broaden unrelated scopes.
- browser errors: verify same-origin deployment, CSRF/session state, CSP and safe HTTPS links.
