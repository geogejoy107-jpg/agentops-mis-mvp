# Template Platform v1 Evidence Index

Current candidate state: **NOT_RELEASED**; `canonical=false`.

This index separates current-candidate evidence from retained exact-object
history. It is not a final receipt, release authorization, or canonical
provenance record.

## Current candidate evidence

| Evidence | Command or artifact | Current meaning |
| --- | --- | --- |
| Truth authority | `EXACT_RELEASE_ACCEPTANCE_MATRIX_V1.md` | Internal P0/P1/P2 are nonzero. The overall state is `NOT_RELEASED`; overall `BLOCKED_EXTERNALLY` is prohibited until internal closure. |
| Governed local-matrix evidence | exact Git object `b1e82d5edf79a2fe000d6ff1b3e8731fdf8c26d2`; task `tsk_final_exact_head_local_matrix_20260824`; plan `plan_e11cc58c29f60b08`; run `run_gw_4a19cb3ff19e` | The named exact-object local matrix passed. This is not release authorization and does not attest a later documentation object. |
| Documentation successor boundary | this file set, before its successor commit exists | No embedded self-referential future SHA is claimed. After commit, the successor requires separate exact-object validation and an externally recorded identity. |
| CI workflow boundary | local workflow definition at Git object `cb5ba9edc43b6efa67d1fb543227db017a09c191` | Remote CI execution: `NOT_RUN`. Protected-check definition or local execution is not remote CI PASS. |
| Backend gate | exact `b1e82d5edf79a2fe000d6ff1b3e8731fdf8c26d2` | Python 3.11 and 3.14 each passed Runtime 389/skip1 + Research 142 + Career 79 + Quant 73/skip1: 683 tests/two skips per interpreter, 1366/four skips total, zero failures. |
| Frontend/supply chain | exact `b1e82d5edf79a2fe000d6ff1b3e8731fdf8c26d2` | Vite transformed 2295 modules; offline `npm ci` added 285 packages and audited 286 with zero known vulnerabilities. Governed deployed-origin E2E remains open. |
| Security/migration | exact `b1e82d5edf79a2fe000d6ff1b3e8731fdf8c26d2` | 1188 tracked files/zero secret findings; migration rollback/restore, runtime lock and backup/restore smokes passed. No signing, deployment, or live-readback claim follows. |
| Private Host/bundle | exact `b1e82d5edf79a2fe000d6ff1b3e8731fdf8c26d2` | Private Host clean-consumer/lifecycle and full-bundle gates passed locally. The documentation successor and protected remote consumer remain untested. |
| External local SBOM | exact `b1e82d5edf79a2fe000d6ff1b3e8731fdf8c26d2` artifact | CycloneDX 1.5, 1243 components, SHA-256 `46e3df76a88b0a8916de1ce6abecb17903894aece7ce76a5e0398778c3b1851f`; local external artifact only, not tracked/signed canonical provenance. |
| C0 authority review | current independent findings/plans | Four P1 findings remain: stale/malformed authority/TOCTOU, terminal-Run acceptance, forgeable self-hash lifecycle receipts, and caller-controlled unfrozen route/profile/provider/model/budget values. Plans: `plan_2764a098a5556d6a`, `plan_5fbb3fb4cd331b9d`. |
| C1 Research review | rejected candidate `1caf25539...` | SQLite deadline overrun, Crossref timeout misclassification, and fixed OpenSSL subprocess timeouts require plan `plan_3a3561b8ccc3188a` plus independent review. |
| C2 Career review | exact C2 source successor `2181e9c870c109e09c126b832feea7e540d83785`; rejected predecessor `16751a53...`; provisional C0 object `896aacf...` | Independent exact-source spec-conformance review APPROVE with P0/P1/P2 zero; focused regressions passed 5/5 and the real SIGTERM-ignore kill-fallback probe passed 1/1 with exit code -9. Provisional `896aacf...` passed Career 89/89 and HTTP 11/11 on each Python, but it is not the final integration object. Four shared P0 prerequisites, official 48-month evidence, final integration review and release authorization remain open. |
| C3 Quant review | rejected candidate `1af116dc...` | External verifier weaker than builder and malformed nested JSON exception leakage remain internal blockers. Plans: `plan_198ba4586b02bdbe` and preparation-only `plan_4c41846f689ae9b5` after approval. |
| Shared CLI surface | parser inspection/tests | `agentops template` mounts `research-lab` with exactly `read` and `execute`; it does not mount `career` or `quant-research`. Domain dispatchers do not constitute shipped shared CLI commands. |
| Research reads | `build_research_read_handlers` and route tests | Exact persisted `attempts/logs` observation is mounted. Claims that attempt logs remain unavailable are stale. |
| Research writes | `WRITE_OPERATIONS`, `build_research_write_handlers`, `/settings` and runtime-health/health readback | Fifteen write operations are declared, but mounts are configuration-dependent. Without injected capabilities only `budgets/evaluate` is mounted; `mounted_write_operations` is the authoritative composition readback. |
| Career/Quant shared HTTP writes | shared dispatcher/fallback tests | Domain POST handlers return no success and shared fallback emits typed 503 `template.production_core_ports_unavailable`, `canonical=false`, and false-success omission until all four P0 prerequisites close. |
| openJiuwen v1 | resolution locks and `OPENJIUWEN_LOCAL_RUNTIME_SMOKE_RECEIPT.yaml` | Existing adapter is pinned to `openjiuwen==0.1.16`; local upstream no-provider TeamRuntime evidence is not a governed MIS provider/domain/Core receipt. |
| JiuwenSwarm v2 | reviewed design `JIUWENSWARM_RUNTIME_V1.md` | Official `release_0.2.3`, source commit `048945398cc10d10626f6593085c33413af5421e`, wheel SHA-256 `b0bb02b030e66a5a12c492ff5a06e91c0f9e207d49dce93bcc174a76916c3430`; `DESIGN_REVIEWED / IMPLEMENTATION_ABSENT / RUNTIME_UNAVAILABLE`. |
| Security subprocess boundary | `core_receipt_issuer.py`, `trust.py`, security tests | No shell or caller-controlled executable/package URI is accepted. Fixed-argv OpenSSL subprocesses and bounded operator-owned key/trust paths remain reviewed attack surfaces. |
| External-resource gates | `EXTERNAL_RESOURCE_GATES.md` and exact matrix | Research provider/GPU/SSH/optional Slurm, Career official simulator/48-month, Quant official data/backtest, protected remote CI, and governed deployment/readback are open. They do not waive internal defects. |

## Retained historical exact-object evidence

The rows below are exact-object audit history only. They do not attest later
authority, Research, Quant, JiuwenSwarm, packaging, documentation, or workflow
changes.

| Evidence | Exact historical object or artifact | Exact-object scope |
| --- | --- | --- |
| Independent runtime-code review | `1ba58e558a78bde24f00e768bc7c89fead226070` | `APPROVE`, P0=0/P1=0/P2=0 for that object only; not current release authorization. |
| Historical full matrix | `1ba58e558a78bde24f00e768bc7c89fead226070` | 419 tests/two skips per interpreter, 838/four skips total. |
| Historical tested successor | `7df8400f696f58a5ee8dc99b803e78da18f6fac0` | 420 tests/two skips per interpreter, 840/four skips total, plus clean-machine evidence; not current-head acceptance. |
| Audit streaming lineage | `2d3501b9...` -> `87a95d9d...` -> `1ba58e558a78bde24f00e768bc7c89fead226070` | Cursor streaming, streaming-only regression, shared SQLite snapshot and WAL concurrent-append behavior for that lineage. |
| Historical frontend/security | exact `1ba58e558a78bde24f00e768bc7c89fead226070` | 2294-module build, zero npm vulnerabilities, 1169-file zero-finding scan, and 156 bridge checks without external readiness reads. |
| Historical wheel | historical build/install evidence through `7df8400f696f58a5ee8dc99b803e78da18f6fac0` | Byte-identical SHA-256 `5a44c2038c0862079ff77e7ae606f6fe550850110321e1fbc4c6a6868548f3fd`; isolated Python 3.11/3.14 install/import/CLI-help readback. |
| Historical source archive | exact `7df8400f696f58a5ee8dc99b803e78da18f6fac0` | SHA-256 `a74e4a7a546f41037da362c6c9101acf315f67d9489590eb45e980631ff23d65`; tracked tree only. |
| Historical external RC SBOM | exact `7df8400f696f58a5ee8dc99b803e78da18f6fac0` | CycloneDX 1.5, 1243 components, SHA-256 `47528fd2121c0a6227b1d088decd93449727fe0a6c30e4d589862463dec4e7a9`; temporary external evidence, not release/canonical provenance. |
| Historical clean-machine RC | exact `7df8400f696f58a5ee8dc99b803e78da18f6fac0` | Ten command gates, isolated home/tmp/SQLite, zero forbidden files, and no external provider/live execution. |

At release-candidate time, record exact Git SHAs, command outputs, hashes,
timestamps, remote protected-check results, independent reviewer identities, and
governed readback receipts in MIS without raw secrets, prompts, or responses.
Nothing in this index claims `main`, Canonical, release, deployment, or a future
final SHA.
