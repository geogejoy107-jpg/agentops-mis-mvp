# Template Platform v1 release checklist

Status: Candidate / Canonical=false

Governed local-matrix evidence head:
`b1e82d5edf79a2fe000d6ff1b3e8731fdf8c26d2`

Current candidate state: **NOT_RELEASED**.

This is an interim checklist, not `FINAL_STATE` and not a release receipt.
Main merge, tag, deployment and canonical promotion remain prohibited until
every applicable gate passes on one exact integration commit.

## Current blockers that must not be hidden by green tests

- Close the four current C0 P1 authority/runtime findings.
- Keep Career/Quant mutations fail closed until the four shared P0 enablement
  prerequisites are independently closed.
- Replace the rejected Research deadline and Quant verifier candidates with
  their current approved-plan implementations and exact reviews.
- Implement and independently verify the reviewed JiuwenSwarm bounded-sidecar
  contract. Design-only approval is not implementation acceptance.
- Commit this truth-document successor without an invented self-SHA, then run
  exact-object validation and record its identity externally. The passing
  `b1e82d5...` matrix cannot automatically attest a later documentation object.
- Obtain real provider/GPU, official Career simulator and approved Quant
  data/backtest receipts.

## Current verified local baseline

The governed exact-object matrix on `b1e82d5edf79a2fe...` passed: Python 3.11
and 3.14 each recorded Runtime 389/skip1 + Research 142 + Career 79 + Quant
73/skip1 (683 tests/two skips each; 1366/four skips combined); Vite transformed
2295 modules; offline `npm ci` added 285 packages and audited 286 with zero
known vulnerabilities; and the 1188-file secret scan found zero findings.
Migration rollback/restore, backup/restore, runtime lock, Private Host consumer,
and bundle gates passed. The local external CycloneDX 1.5 SBOM has 1243
components and SHA-256
`46e3df76a88b0a8916de1ce6abecb17903894aece7ce76a5e0398778c3b1851f`.

This baseline is exact-object local evidence only. Protected remote CI,
deployment, live domain integration, signing, release, and production readback
remain `NOT_RUN`, ineligible, or unauthorized. Internal blockers keep the
overall candidate **NOT_RELEASED**.

## Exact release checklist

- Verify the final-pack `SHA256SUMS`, source pack SHA-256, frozen contract and
  integration-base identities.
- Verify every C0/C1/C2/C3/Jiuwen candidate ancestry and exact independent
  review receipt; historical review cannot attest a successor.
- Run Python 3.11 and 3.14 Runtime, Research, Career and Quant suites on the
  exact head. Install and pin `jsonschema` for the required schema gate; label
  any genuinely external skip.
- Run frontend lint/type gates, `npm ci`, production build, dependency audit
  and authenticated browser E2E on the exact commit.
- Run `scripts/template_platform_http_smoke.py` against temporary and governed
  deployed origins; verify machine read/write scope separation, CSRF and all
  security headers.
- Supply `AGENTOPS_TEMPLATE_HTTP_SMOKE_USERNAME` and
  `AGENTOPS_TEMPLATE_HTTP_SMOKE_PASSWORD` only through a temporary or explicitly
  authorized origin's secret channel. Owner bootstrap is default-denied: set
  `AGENTOPS_TEMPLATE_HTTP_SMOKE_ALLOW_OWNER_BOOTSTRAP=true` together with the
  one-time `AGENTOPS_TEMPLATE_HTTP_SMOKE_OWNER_SETUP_CODE` only for a new
  disposable origin or an origin explicitly authorized for Owner initialization.
  Never bootstrap an existing governed origin as part of release smoke.
- Exercise migration upgrade, forced failure, backup readback, rollback and
  single-use restore.
- Exercise runtime unavailable, exact-pin provider, interrupt, checkpoint,
  forged Approval/PreparedAction, resume, cancel, reconcile, restart and every
  uncertain/crash cut point without duplicate side effects.
- Verify Private Host source-to-install closure includes every safe tracked
  `template_runtime/`, `templates/` and `profiles/` file, declares and
  hashes nested manifests, builds byte-identically, and passes clean consumer,
  install/start/upgrade/rollback/uninstall and archive-attack smokes.
- Run cross-template namespace, workspace, permission, migration, event,
  Artifact, Audit and memory isolation.
- Implement JiuwenSwarm source-to-wheel correspondence, strict capability
  migration, per-run stack/profile/team/skill hashes, Core-signed intents and
  receipts, Artifact/ToolCall/Approval/Audit authority, privacy isolation,
  fencing, restart/recovery and governed readback.
- Verify CSP/security headers at the deployed origin; run secret, dependency,
  SBOM, path, symlink, archive and artifact-integrity scans and inspect every
  exception.
- Verify workspace metrics contain token/cost/latency and
  queue/lifecycle/resource counts without raw payloads, secrets, prompts or
  responses.
- Generate exact source/build/profile/migration/test/evidence checksums and an
  external RC SBOM:

  `python3 scripts/generate_template_sbom.py --source-commit $(git rev-parse HEAD) --output /tmp/SBOM_RC.json`

  The tracked candidate retains a non-self-referential source placeholder.
  Only an external artifact may claim the exact commit, and its printed digest
  must be read back before promotion.
- Obtain real Research, Career and Quant integration receipts. Mocks and
  fixtures must remain labelled and cannot satisfy these gates.
- Create MIS ToolCall, Artifact, Evaluation and plan-evidence records, then
  independently read back every ID, exact hash and persisted status.
- Prepare a protected PR only after all internal defects and exact gates close.
  Before any publish write, verify a governed pre-release authorization receipt
  bound to the exact commit and tag. After publication, read back branch checks,
  merge/tag/release identity, deployed health/version/migrations and rollback
  point, then create and independently verify the distinct final receipt.

Never use a post-release final receipt as the authorization prerequisite for
the first release write; that circular design would require a pre-forged
completion claim.

Do not emit final-state YAML until global P0/P1/P2 are zero and the closure
protocol is eligible. While remediation is active, use
`Current candidate state: NOT_RELEASED`; never put that interim descriptor in
the final-state field.
