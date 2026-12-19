# Template Platform v1 Decisions and Backlog

## Accepted decisions

- MIS Core remains sole authority; templates own only domain state and injected shared adapters.
- Registry identity is publisher/template/version; installation identity is workspace/template.
- Approval binds canonical action bytes, Run/Audit and revision; execution is idempotent and receipt-based.
- openJiuwen is exact-pinned and fail-closed; unavailable is preferable to false success.
- Runtime storage is reference-only; raw prompts/responses and credentials are denied.
- Migration and outbox state is persisted and restart-safe, never process-local authority.
- Human browser and machine Agent identities/scopes remain separate.
- Legacy v1.5 `READY_TO_MERGE` fields are component-history inputs only. Current
  release, publish, and promotion eligibility must fail closed against this
  platform authority, the current defect ledger, exact commit/tag binding, and
  a governed authorization readback.
- Pre-release publish authorization and post-release final acceptance are
  different receipts. A final deployment/readback receipt can promote
  canonical state only after publication; it must never be pre-forged or used
  to authorize the first external write.
- Dated branch plans, handoff prompts, research baselines, and “next slice”
  notes remain provenance only when marked `HISTORICAL_*` or `SUPERSEDED_*`;
  they cannot select current priority or override this backlog.

## Release backlog (not deferrable for production)

- Obtain independent C0/C1/C2/C3 PASS with P0/P1/P2 zero.
- Complete shared domain router/CLI/AppShell mounts and cross-template concurrency/recovery E2E.
- Run real openJiuwen and domain external acceptance with trusted signed receipts.
- Validate HTTPS ingress limits, trusted verifier/key rotation, off-host backup restore, release signing and CI provenance.
- Establish a trusted pre-release authorization receipt/readback bound to the
  exact commit and tag before any release-publish job receives write authority.
- Create exact integration evidence index, final PR checks, deployment readback and final release receipt.
