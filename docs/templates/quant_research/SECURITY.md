# Quant Research security model

- Workspace/project/run IDs are validated and every repository read is jointly
  workspace/project-scoped.
- Domain records are immutable and hash-bound, every read rehashes stored JSON,
  reconstructed snapshots rehash their complete market-data body, and checkpoint
  state is hash-verified and optimistically versioned.
- Risk approval binds the complete canonical proposal body, not just a proposal
  or Evaluation ID. The same proposal hash is required by RiskDecision,
  protocol, backtest, report, audit and final receipt; restart performs durable
  record plus Core Artifact/Evaluation readback before any execution.
- The complete RiskDecision has its own canonical hash and deterministic ID,
  propagated through checkpoint, protocol, backtest, report, audit and receipt.
  Restart replays the original fixed Core Artifact/Evaluation idempotency keys
  and requires the original IDs, so synchronized local DB/checkpoint rewrites
  cannot substitute new Core evidence.
- The initialized checkpoint freezes workspace/project/identity/permission/task/
  plan/run, PreparedAction, Approval, action hash and code commit. Resume rejects
  any replacement authority tuple before another governance or domain action.
- Every Core authority response is an exact C0 receipt envelope verified by the
  operator-configured `TrustedCoreReceiptVerifier`. Governance, runtime,
  official-data acceptance, evidence, memory, transactional outbox, API
  permission/PreparedAction, migration authorization and lifecycle receipt
  paths each use a distinct purpose and exact field binding set. Truth-shaped
  mappings, wrong-purpose
  receipts, unknown/revoked keys, altered payloads and forged signatures fail
  closed before they can promote a workflow phase or final `QuantReceipt`.
- The ordinary production constructors retain no C0 verifier, path, store, or
  verification implementation. Every Core receipt is verified only after its
  external callback returns by freshly calling C0's operator factory and then
  the zero-field verifier's sealed `verify`. C0 alone owns operator-path
  validation, descriptor-bound store identity, revocation and OpenSSL selection.
  `SnapshotBuilder.build` follows the same rule for official-data acceptance.
  Production mounts expose no verifier parameter or test constructor. C0 rejects
  arbitrary construction, `object.__setattr__` state injection, same-path store
  replacement and class-level `verify` monkeypatches, including attacks from
  governance callbacks. Private signing keys exist only in tests.
- Provider URLs require HTTPS and an explicit hostname allowlist. URL-embedded
  credentials are denied. Secrets are opaque external references only.
- Import row counts are bounded. CSV schema, numeric finiteness, duplicates,
  missing rows, cutoff, membership and corporate-action reconciliation are
  validated before persistence.
- The content-addressed cache rejects unsafe keys, symlinks and hash mismatch.
- Official mode accepts only the HTTPS provider plus a
  `quant.core.official_data.receipt` envelope verified by the same operator-owned
  C0 Ed25519 trust store. Provider, dataset, request/data hash, source version,
  license, workspace, run, decision and revocation fields are exact bindings.
  Local files, caller-owned RSA stores, self-reported flags, forged signatures,
  payload changes, wrong purposes/bindings and revoked receipts fail closed.
- External import is high risk and requires Core Approval. Broker order
  execution is critical/default deny and the entrypoint always raises.
- Migration methods require exact operation/action/input binding. Restore writes
  and fsyncs a hash-bound recovery journal before database overwrite and asks
  Core to revalidate the already approved action during crash recovery.
- Memory remains candidate-only. Raw prompts, responses, transcripts, customer
  data and credentials are omitted from domain/evidence records.
- Report claims require 100% Artifact binding. Receipt hashes cover snapshot,
  cutoff, exact code commit, protocol, costs and Core evidence IDs.

Security tests cover path ownership, secret patterns, production stubs,
workspace isolation, provider validation, cache traversal/integrity, broker
denial, checkpoint tampering, real Ed25519 positive receipts and forged
structural/signature/payload/purpose/binding negatives. Shared auth/CSRF/session, SBOM and dependency
scanning remain C0 release gates.
