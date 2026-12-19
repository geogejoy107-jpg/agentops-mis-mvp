# Template Platform v1 candidate release notes

Status: Candidate / Canonical=false

Governed local-matrix evidence head:
`b1e82d5edf79a2fe000d6ff1b3e8731fdf8c26d2`

Current candidate state: **NOT_RELEASED**.

This is an interim engineering record, not `FINAL_STATE` and not a final
release receipt. The candidate has not been merged to `main`, tagged, signed,
published or deployed.

## Current reviewed slices

- The Career UI range `60d6cc4b..3e588293` adds the production stylesheet and
  independently passes P0=0/P1=0/P2=0. Its Vite build transformed 2295 modules;
  real same-origin desktop and mobile flows passed, including AA footer
  contrast. This result covers that UI slice only.
- `ced15b51419aadfbd1cae726ab426c1e08426bd5` adds the reviewed
  `canonical:false` JiuwenSwarm runtime contract. It freezes official stable
  target `release_0.2.3`, commit
  `048945398cc10d10626f6593085c33413af5421e` and wheel SHA-256
  `b0bb02b030e66a5a12c492ff5a06e91c0f9e207d49dce93bcc174a76916c3430`.
  The design review passed P0=0/P1=0/P2=0; no sidecar or governed JiuwenSwarm
  runtime has been implemented.
- The first broad gate run on `ced15b5...` exposed a real Private Host bundle
  defect: the archive contained `server.py` but omitted the tracked Template
  Platform runtime. The correction selects all 116 safe tracked files under
  `template_runtime/`, `templates/` and `profiles/`, records nested domain
  manifests, and makes the installer verify the same relative-path set. The
  governed exact-object matrix on `b1e82d5...` now passes the Private Host
  consumer/lifecycle and full-bundle gates locally.

## Open internal release blockers

- The current C0 authority/runtime audit has four P1 findings: stale or
  malformed authority plus TOCTOU, terminal-Run acceptance, forgeable
  self-hash lifecycle receipts, and caller-controlled unfrozen
  route/profile/team/provider/model/budget values. Current remediation plans
  require human approval before execution.
- Career and Quant mutations remain fail closed behind four P0 prerequisites:
  one canonical domain-intent hash, domain effects bound to C0 resume,
  identifiers/project binding compatible with the native C0 graph, and
  domain-specific least-privilege permissions.
- Research candidate `1caf25539...` is rejected for deadline-accounting and
  timeout-classification defects. Quant candidate `1af116dc...` is rejected
  because its verifier is weaker than its builder and malformed nested JSON
  escapes as Python exceptions. Their replacement plans are not executed.
- JiuwenSwarm remains design-only. Its critical implementation plan requires
  human approval, then independent supply-chain, authority, privacy, fencing,
  recovery and real-runtime acceptance.

These are internal blockers. Therefore the overall project must not be called
`BLOCKED_EXTERNALLY`, even though real provider/GPU, the official Career
simulator, approved Quant data, protected-repository checks and governed
deployment are also unavailable or unauthorized.

## Current local verification

On exact `b1e82d5edf79a2fe...`, Python 3.11 and 3.14 each pass Runtime
389/skip1, Research 142, Career 79 and Quant 73/skip1: 683 tests/two documented
skips per interpreter, 1366/four skips and zero failures combined. Vite
transformed 2295 modules. Offline `npm ci` added 285 packages and audited 286
with zero vulnerabilities. The secret scan covered 1188 files with zero
findings; migration rollback/restore, backup/restore, runtime-lock, Private Host
consumer, and full-bundle checks passed. The external local CycloneDX 1.5
evidence contains 1243 components and has SHA-256
`46e3df76a88b0a8916de1ce6abecb17903894aece7ce76a5e0398778c3b1851f`.

This is a governed local exact-object matrix PASS, not a release PASS. The
documentation successor containing these notes has no embedded future self-SHA
and requires post-commit exact-object validation. Protected remote CI,
deployed-origin/live integration, signing, tag, release, production readback,
and a final receipt remain `NOT_RUN`, ineligible, or unauthorized.

## Retained historical evidence

| Exact object | Retained evidence | Limitation |
| --- | --- | --- |
| `3809747e0f52d0c25c40912f2356701ab8304e9e` | 832 tests/four skips across Python 3.11/3.14 plus security and lifecycle gates. | Historical ancestor only. |
| `89162a900cce51b9722a13252740cb58db128d12` | Three-manifest lifecycle/isolation/restart, package and 1243-component SBOM evidence. | Historical ancestor only. |
| `1ba58e558a78bde24f00e768bc7c89fead226070` | Independent review reported P0=0/P1=0/P2=0 for that exact object. | Does not attest current authority, Research, Quant, Jiuwen or packaging changes. |
| `7df8400f696f58a5ee8dc99b803e78da18f6fac0` | 840 tests/four skips and clean-machine evidence. | Historical tested successor, not current-head acceptance. |

Historical results remain evidence for their exact objects and cannot be
promoted to current-head acceptance.

## Release boundary

No protected PR, remote CI, merge, tag, release, signature, deployment or
health/version/migration readback is claimed. Those actions are not eligible
until internal findings are zero and exact-head gates pass, and they remain
subject to their own governed authorization. No final release receipt or
canonical promotion may be created from this candidate note.
