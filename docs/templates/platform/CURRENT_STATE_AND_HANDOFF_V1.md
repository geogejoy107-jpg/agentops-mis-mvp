# Template Platform v1 Current State and Handoff

Current candidate state: **NOT_RELEASED**; `canonical=false`.

Working branch: `integration/template-platform-int002`. This document is an
interim handoff, not `FINAL_STATE`, release authorization, a merge to `main`, a
tag, a deployment receipt, or a canonical promotion.

## Current candidate truth

The current truth source is
`docs/templates/platform/EXACT_RELEASE_ACCEPTANCE_MATRIX_V1.md`. The latest
governed exact-object local matrix is bound to
`b1e82d5edf79a2fe000d6ff1b3e8731fdf8c26d2` and passed. Its governed records
are task `tsk_final_exact_head_local_matrix_20260824`, plan
`plan_e11cc58c29f60b08`, and run `run_gw_4a19cb3ff19e`. This documentation
successor does not embed a self-referential future SHA and must receive separate
post-commit exact-object validation before its own object can inherit any gate
result. Workflow presence is not execution evidence: protected remote CI,
deployment, and live production readback remain `NOT_RUN` or unauthorized.

| Lane | Current decision | Exact blocker or boundary |
| --- | --- | --- |
| C0 shared authority/runtime | `INTERNAL_REMEDIATION_REQUIRED` | Four open P1 findings remain: stale or malformed authority/TOCTOU; terminal-Run acceptance; forgeable self-hash lifecycle receipts; and caller-controlled unfrozen route/profile/provider/model/budget values. Current plans are `plan_2764a098a5556d6a` and `plan_5fbb3fb4cd331b9d`. |
| C1 Research | `INTERNAL_REMEDIATION_REQUIRED` | Candidate `1caf25539...` was rejected for SQLite deadline overrun, Crossref timeout misclassification, and fixed OpenSSL subprocess timeouts. Current plan: `plan_3a3561b8ccc3188a`. |
| C2 Career | `SOURCE_SUCCESSOR_APPROVED / INTEGRATION_PENDING`; shared writes fail closed; `NOT_RELEASED` | Exact C2 source successor `2181e9c...` closed the four findings from rejected `16751a53...` and received independent spec-conformance approval with P0/P1/P2 zero: service/helper global-disable enforcement and test-trust rejection, terminate→bounded-join→kill→bounded-join with final liveness proof, production provenance plus fresh C0 health reverification, and exact replay schema with service-owned truth written last. This is source-scope approval only. Four shared P0 prerequisites, final integrated-object review, official simulator/48-month receipts and release authorization remain open; no atomic verify-and-execute claim is made. |
| C3 Quant | `INTERNAL_REMEDIATION_REQUIRED`; writes fail closed | Candidate `1af116dc...` was rejected because its external verifier was weaker than its builder and malformed nested JSON leaked Python exceptions. Current plans are `plan_198ba4586b02bdbe` and, after approval, preparation-only shared plan `plan_4c41846f689ae9b5`. |
| JiuwenSwarm | `DESIGN_REVIEWED / IMPLEMENTATION_ABSENT / RUNTIME_UNAVAILABLE` | The reviewed `canonical:false` design freezes official `release_0.2.3`, source commit `048945398cc10d10626f6593085c33413af5421e`, and wheel SHA-256 `b0bb02b030e66a5a12c492ff5a06e91c0f9e207d49dce93bcc174a76916c3430`; no governed sidecar/runtime or v2/v3 evidence exists. |
| Private Host packaging | `PASS_LOCAL_EXACT_OBJECT` on `b1e82d5...`; documentation successor validation pending | The earlier missing `template_runtime` install was fixed. The governed `b1e82d5...` matrix passed clean-consumer/private-host lifecycle and full-bundle gates. This documentation successor still requires its own post-commit exact-object validation. |
| Overall release | `NOT_RELEASED` | Internal P0/P1/P2 are nonzero. Overall `BLOCKED_EXTERNALLY` is therefore ineligible; main merge, protected remote CI, signing, tag, deployment, version/health readback, and a final receipt remain absent or unauthorized. |

Release authorization is deliberately two-stage. A trusted governed
**pre-release authorization receipt** bound to the exact commit and tag is
required before the first publish write. The **final release receipt** can be
created only after publish/deploy and exact health/version/readback; it is used
for final acceptance and canonical promotion, never pre-forged as permission to
create the release.

### Current mounted surfaces

- The shared `agentops template` parser mounts only `research-lab`, with exactly
  `read` and `execute`. It does not mount `career` or `quant-research`; their
  domain dispatchers are declaration/reference surfaces, not shipped shared CLI
  subcommands.
- Research includes the exact persisted `attempts/logs` read handler. Its 15
  declared write operations are configuration-dependent: without injected
  capabilities `build_research_write_handlers()` mounts only
  `budgets/evaluate`. The `/settings` and runtime-health/health readback field
  `mounted_write_operations` is authoritative for a composition. Purpose,
  protected Gateway, signer, provider, migration, and execution dependencies
  continue to fail closed when absent.
- Career and Quant governed GET/read surfaces are mounted in the shared HTTP
  composition. Shared Career/Quant POST routes remain deliberately unavailable;
  they fall through to typed HTTP 503
  `template.production_core_ports_unavailable`, with `canonical=false` and
  false success omitted, until all four shared P0 prerequisites close.
- Existing Career/Quant grants are revalidated on every resolution and fail
  closed after compatibility, lifecycle, registry, frozen-manifest,
  signature-policy, or current trust/revocation drift.
- The existing `openjiuwen==0.1.16` adapter/local TeamRuntime smoke and the
  JiuwenSwarm `release_0.2.3` design are distinct generations. Neither local
  no-provider evidence nor the design-only v2 target is a governed MIS provider,
  domain workflow, Core Run/Artifact readback, or production-runtime PASS.

### Current evidence boundary and next handoff

The governed exact-object local matrix on
`b1e82d5edf79a2fe000d6ff1b3e8731fdf8c26d2` passed. Python 3.11 and 3.14 each
recorded Runtime 389/skip1 + Research 142 + Career 79 + Quant 73/skip1: 683
tests with two documented skips per interpreter, 1366 tests/four skips and zero
failures combined. Vite transformed 2295 modules. Offline `npm ci` added 285
packages and audited 286 with zero known vulnerabilities. The 1188-file secret
scan had zero findings; migration rollback/restore, backup/restore, runtime
lock, Private Host consumer, and full-bundle gates passed. The external local
CycloneDX 1.5 SBOM contains 1243 components and has SHA-256
`46e3df76a88b0a8916de1ce6abecb17903894aece7ce76a5e0398778c3b1851f`.

Those results admit only that exact local object and the named local gates.
They do not attest this uncommitted documentation successor, protected remote
CI, a deployed origin, real domain integrations, signing, tag, release, or
production readback. The successor must be committed and validated as an exact
object without inventing an embedded self-SHA.

Safe work may continue on internal remediation, exact tests, independent review,
documentation, and packaging. Real Research provider/GPU/SSH/optional Slurm,
Career official simulator/48-month evidence, Quant official data/backtest, and
governed deployment remain isolated external gates. They do not waive any
internal blocker and cannot justify an overall `BLOCKED_EXTERNALLY` state while
internal defects remain.

## Retained historical exact-object evidence

The following evidence remains valid only for the exact historical objects. It
must not be read as current-head admission.

- `1ba58e558a78bde24f00e768bc7c89fead226070` received independent
  exact-object `APPROVE`, P0=0/P1=0/P2=0, and recorded 419 tests/two skips per
  interpreter (838/four skips total), a 1169-file zero-finding security scan,
  zero npm vulnerabilities, and 156 bridge checks without external-resource
  readiness reads.
- `7df8400f696f58a5ee8dc99b803e78da18f6fac0` recorded 420 tests/two skips per
  interpreter (840/four skips total), clean-machine evidence, source archive
  SHA-256 `a74e4a7a546f41037da362c6c9101acf315f67d9489590eb45e980631ff23d65`,
  byte-identical wheel SHA-256
  `5a44c2038c0862079ff77e7ae606f6fe550850110321e1fbc4c6a6868548f3fd`,
  and temporary CycloneDX RC SBOM SHA-256
  `47528fd2121c0a6227b1d088decd93449727fe0a6c30e4d589862463dec4e7a9`.

These exact-object results remain retained audit evidence. They do not attest
the later authority, Research, Quant, JiuwenSwarm, packaging, documentation, or
CI-workflow changes and cannot be promoted into a current release decision.
