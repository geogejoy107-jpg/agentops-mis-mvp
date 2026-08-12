# Deployment, Backup and Troubleshooting v1

## Deployment

Build with the exact lockfiles (`npm ci`, production build) and generate the CycloneDX SBOM. Run behind an HTTPS reverse proxy with request/concurrency/rate limits; do not expose the development `ThreadingHTTPServer` directly to the public internet. Configure human auth, machine token administration, a durable SQLite volume/backup policy and trusted external provider/verifier stores. Keep raw credentials in approved secret providers only.

Production configuration is fail closed:

- `AGENTOPS_DEPLOYMENT_MODE=production` disables unsigned manifests.
- `AGENTOPS_TEMPLATE_TRUST_STORE` must be an absolute, non-symlink, non-group/world-writable JSON trust store containing revocable Ed25519 public keys. Verified manifests also require all declarations to be registered in `DEFAULT_TEMPLATE_ENTRYPOINTS` by trusted startup code; manifest strings are never dynamically imported.
- `AGENTOPS_OPENJIUWEN_GATEWAY_URL` must be an HTTPS origin and `AGENTOPS_OPENJIUWEN_GATEWAY_TOKEN` comes from the deployment secret provider. Missing or invalid settings make runtime health unavailable; they never produce a false success.
- `AGENTOPS_CORE_RECEIPT_TRUST_STORE` uses the same safe-file constraints and contains public keys with explicit `purposes`. Domain composition calls `build_core_receipt_verifier()` and receives only a verifier implementing `CoreReceiptVerifierPort`; no signing key or HMAC secret crosses into a domain.

The Core receipt envelope is `algorithm`, `key_id`, `purpose`, `payload_sha256`, and base64 `value`. Core signs canonical JSON `{ "purpose": ..., "payload": ... }`. Verification rechecks revocation, purpose, canonical payload hash, signature, and caller-provided exact bindings.

## Backup and restore

Before release, take a consistent encrypted database/filesystem backup and verify restore on another instance. Template upgrades create a checksum-bound snapshot before mutation. A failed approved migration can use its persisted single-use restore; successful version rollback must use a newly prepared/approved rollback plan. Preserve archived installation/receipt rows and Core audit/outbox evidence.

## Troubleshooting

- `runtime unavailable`: compare Python, exact openJiuwen version/hash and provider configuration; do not mark success.
- `approval invalid` or `action hash mismatch`: discard stale preview and prepare again; never edit IDs manually.
- `idempotency conflict`: read the prior operation/request and decide whether the key was reused for different bytes.
- `dead_letter`: inspect safe reason/hash/correlation metadata, fix consumer/schema, then replay with a new key.
- migration failure: verify persisted backup/plan checksums and use the original Run/Audit/action hash for restore.
- permission denied: verify workspace identity and `templates:read`/`templates:write`; do not broaden unrelated scopes.
- browser errors: verify same-origin deployment, CSRF/session state, CSP and safe HTTPS links.
