# Template Platform v1 exact release acceptance matrix

Status: Candidate / Canonical=false  
Source pack SHA-256: `f0b39687e21157b01d93c22c9820728c9a8a450d94f8ee22ffbc485decdd813b`  
Frozen contract: `1bce8f9e0312df9a29635a6988b62cd297b1ab14`  
Integration base: `df84e872f987edf07c8dabade6adac4613ca9182`

Working branch: `integration/template-platform-int002`

Governed local-matrix evidence head:
`b1e82d5edf79a2fe000d6ff1b3e8731fdf8c26d2`

Current candidate state: **NOT_RELEASED**.

This is an interim descriptor, not `FINAL_STATE` and not a final release
receipt. The Final Pack permits only `COMPLETE`, `BLOCKED_EXTERNALLY`, or
`FAILED` at final closure. None is assigned here.

The governed exact-object local matrix on `b1e82d5edf79a2fe...` passed. Its
records are task `tsk_final_exact_head_local_matrix_20260824`, plan
`plan_e11cc58c29f60b08`, and run `run_gw_4a19cb3ff19e`. This documentation
successor intentionally contains no self-referential future SHA and requires
separate post-commit exact-object validation. Independent defect closures, real
integrations, protected remote CI, deployment readback, and a final receipt
remain open or unauthorized.

## Current-head truth snapshot

| Lane | Current evidence | Current decision | Required closure |
| --- | --- | --- | --- |
| C0 shared authority/runtime | The current authority audit has four open P1 findings: stale or malformed authority/TOCTOU, terminal-Run acceptance, forgeable self-hash lifecycle receipts, and caller-controlled unfrozen route/profile/provider/model/budget values. | INTERNAL_REMEDIATION_REQUIRED | Human approval and exact execution of current plans `plan_2764a098a5556d6a` and `plan_5fbb3fb4cd331b9d`, followed by independent review and full gates. |
| C1 Research | Candidate `1caf25539...` was rejected for SQLite deadline overrun, Crossref timeout misclassification and fixed OpenSSL subprocess timeouts. | INTERNAL_REMEDIATION_REQUIRED | Execute approved current plan `plan_3a3561b8ccc3188a`; prove one absolute deadline across SQLite, network and signature/replay work. Real provider/GPU/SSH/optional Slurm receipts remain separate external gates. |
| C2 Career | Exact C2 source successor `2181e9c...` closed the four P1 findings from rejected `16751a53...` and received independent spec-conformance approval with P0/P1/P2 zero. Focused regressions passed 5/5 plus one real SIGTERM-ignore kill-fallback probe; provisional C0 object `896aacf...` passed Career 89/89 and HTTP 11/11 on each Python. Neither object is the final integration or release object, and no atomic verify-and-execute claim is made. | SOURCE_SUCCESSOR_APPROVED; SHARED P0 OPEN; INTEGRATION_PENDING; NOT_RELEASED | Close the four shared domain-intent/authority/identifier/least-privilege prerequisites; independently review the final integrated exact object; then add the signed official 48-month recovery/replay/multiseed/leakage/independent-score receipt suite and obtain release authorization before official acceptance can be enabled. |
| C3 Quant | Candidate `1af116dc...` was rejected because the external verifier was weaker than the builder and malformed nested JSON leaked Python exceptions. That rejected object is absent from the current tree; reviewed predecessor `5dbcf51d...` exposes only a descriptor exporter and no production submission verifier. Shared POST routes remain disabled behind the same four P0 prerequisites. | INTERNAL_REMEDIATION_REQUIRED; WRITE PATH FAIL-CLOSED | Execute current verifier plan `plan_198ba4586b02bdbe` and preparation-only shared plan `plan_4c41846f689ae9b5` only after approval; implement one canonical exporter/verifier contract, then obtain target-data and real-backtest receipts. |
| JiuwenSwarm | Official `release_0.2.3` identity is frozen in a reviewed `canonical:false` design at `ced15b51419aadfbd1cae726ab426c1e08426bd5`. No sidecar, capability v2, signed intent/receipt v3 or governed runtime exists. | DESIGN_REVIEWED / IMPLEMENTATION_ABSENT / RUNTIME_UNAVAILABLE | Execute critical plan `plan_5e3132de16bc7d1d` only after human approval; independently prove source-wheel correspondence, Core authority, privacy, fencing, recovery and real readback. |
| Private Host packaging | The earlier `ced15b5...` run reproduced a missing `template_runtime` install. The governed `b1e82d5...` matrix verifies the corrected source/install set, nested manifest hashing, Private Host consumer/lifecycle, and full-bundle behavior. | PASS_LOCAL_EXACT_OBJECT; DOCUMENTATION_SUCCESSOR_VALIDATION_PENDING | Preserve the exact `b1e82d5...` evidence, then commit and validate this documentation successor as its own exact object. Protected remote consumer/CI and deployment remain separate gates. |
| Overall release | Internal P0/P1/P2 are nonzero; remote CI for the current local head is absent; main merge, tag, signing, deployment and health/version readback are unauthorized or not eligible. | NOT_RELEASED | Internal defects and tests must close before external-only classification is even eligible. |

The P0 prerequisites for the shared Career/Quant write path are:

1. one canonical domain-intent hash instead of three inconsistent Quant hashes;
2. domain side effects bound to C0 resume, not generic authority consumption;
3. Career identifiers and project binding compatible with the native C0 graph;
4. domain-specific least-privilege permissions instead of generic
   `templates:write`.

Until all four close, the current 503/fail-closed behavior is required and is
not a missing error handler.

## Current local gate evidence

| Gate family | Exact evidence | Current result | Boundary |
| --- | --- | --- | --- |
| Backend | Exact `b1e82d5...`: Python 3.11 and 3.14 each passed Runtime 389/skip1 + Research 142 + Career 79 + Quant 73/skip1. | 683 tests/two documented skips per interpreter; 1366/four skips combined; zero failures. | Exact-object local evidence only. It does not attest this documentation successor or real domain integrations. |
| Frontend | Exact `b1e82d5...`: Vite production build transformed 2295 modules; offline `npm ci` added 285 packages and audited 286. | PASS_LOCAL, zero npm vulnerabilities. | Frontend lint/type closure and governed deployed-origin E2E remain open. |
| Security and migration | Exact `b1e82d5...`: 1188 files/zero secret findings; migration rollback/restore, runtime lock and backup/restore smokes passed. | PASS_LOCAL. | No protected remote CI, deploy, signing, or live-readback claim. |
| SBOM | External local evidence bound to exact `b1e82d5...`: CycloneDX 1.5, 1243 components, SHA-256 `46e3df76a88b0a8916de1ce6abecb17903894aece7ce76a5e0398778c3b1851f`. | PASS_LOCAL_ARTIFACT. | Not tracked canonical provenance and not a signed release SBOM. |
| Packaging | Exact `b1e82d5...` passed Private Host clean-consumer/lifecycle and full-bundle gates after the source-to-install correction. | PASS_LOCAL_EXACT_OBJECT. | This documentation successor needs post-commit exact-object validation; protected remote consumer/CI and governed deployment remain open. |
| HTTP/browser boundary | Exact `b1e82d5...` loopback HTTP checks passed reader 200, reader write denial 403, invalid writer 400, required headers, and scope separation. Career range through `3e588293...` retains its slice-specific desktop/mobile QA. | PASS_LOCAL for the named checks. | Not deployed-origin, live-product, or current-successor browser acceptance. |

## Retained historical candidate lineage — not current-head admission

| Object | Retained evidence | Scope limitation |
| --- | --- | --- |
| `3809747e0f52d0c25c40912f2356701ab8304e9e` | 832 tests/four skips across Python 3.11/3.14, security and targeted lifecycle evidence. | Historical ancestor only. |
| `89162a900cce51b9722a13252740cb58db128d12` | Three-manifest lifecycle/isolation/restart, package and 1243-component SBOM evidence. | Historical ancestor only. |
| `1ba58e558a78bde24f00e768bc7c89fead226070` | Independent review reported P0=0/P1=0/P2=0 for that exact object. | Does not attest current authority, Research, Quant, Jiuwen or packaging changes. |
| `7df8400f696f58a5ee8dc99b803e78da18f6fac0` | 840 tests/four skips and clean-machine evidence. | Historical tested successor; not current-head acceptance. |

Historical PASS results remain valid for their exact objects. They cannot be
promoted into a current release decision without exact-head rerun and review.

## Domain real-integration gates

| Lane | Required final acceptance | Current state |
| --- | --- | --- |
| Research | Governed openJiuwen/JiuwenSwarm provider flow, real repository/data, authorized GPU/SSH target, long task, disconnect/preemption, restart, checkpoint/resume, metric/artifact transfer and Claim Gate. | NOT_RELEASED — internal deadline/authority correction and external-resource gates are open. |
| Career | Official target simulator, complete 48-month episode, persisted recovery, replay hash, multiseed, future leakage zero and independent score. | NOT_RELEASED — shared internal P0 prerequisites and official simulator acceptance are open. |
| Quant | Approved target data, hashed cutoff snapshot, full workflow, risk, real backtest, no-lookahead, out-of-sample/rolling validation and complete report evidence. | NOT_RELEASED — internal verifier/shared P0 prerequisites and target-data acceptance are open. |

Mocks and local reference implementations remain useful negative-path evidence;
they cannot satisfy these rows.

## Release and external-write gates

| Step | Precondition | Current state |
| --- | --- | --- |
| Freeze exact integration head | all internal candidate reviews and exact gates pass | NOT_READY |
| Generate release candidate | global P0/P1/P2 = 0 and exact evidence index complete | NOT_READY |
| Create protected PR | release-candidate evidence and rollback point complete | NOT_ELIGIBLE |
| Branch protection/remote CI | protected PR exists for the exact head | NOT_RUN |
| Merge/tag/release | protected checks plus a governed pre-release authorization receipt bound to the exact commit and tag | NOT_AUTHORIZED |
| Deploy and read back | release/tag exact match plus governed deploy action | NOT_ELIGIBLE / NOT_AUTHORIZED |
| Final release receipt | post-release exact health/version/migration/deploy readback verified; never a prerequisite forged before first publish | NOT_READY |
| Canonical promotion | verified final receipt and governed state updates | DENIED |

Every external write follows `prepare -> authorize -> execute once -> readback
-> receipt`. The current candidate state is **NOT_RELEASED**. This is an
interim descriptor, not `FINAL_STATE` and not a final release receipt.
Internal P0/P1/P2 are nonzero, so an overall `BLOCKED_EXTERNALLY` conclusion
is prohibited. `COMPLETE` and `FAILED` are also unsupported.
