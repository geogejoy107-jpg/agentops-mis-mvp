# External resource gates

Status: Candidate / truthful preflight

Canonical: false

Governed local-matrix evidence head:
`b1e82d5edf79a2fe000d6ff1b3e8731fdf8c26d2`

Current candidate state: **NOT_RELEASED** (interim only; not `FINAL_STATE`).

This file inventories external dependencies. It does not claim that only
external blockers remain. Current internal blockers are recorded in
`EXACT_RELEASE_ACCEPTANCE_MATRIX_V1.md`. Fixtures, historical receipts and
successful mocks cannot replace the gates below.

| Gate | Current state | Evidence boundary | Resume action |
| --- | --- | --- | --- |
| Research SSH/GPU long-run | UNKNOWN / NOT_EXECUTED | No Final Pack receipt binds an authorized target, long task, disconnect, restart, checkpoint and resume to the current contract. | Select an authorized target, record secret references only, then execute governed acceptance. |
| Slurm | UNKNOWN PRODUCT BOUNDARY | No verified target-infrastructure ADR establishes whether Slurm is required. | Confirm the target infrastructure; implement and execute Slurm acceptance or record an approved exclusion ADR. |
| Career official simulator | NOT_AVAILABLE | No official package, version, signature or distribution receipt is present. | Supply or locate the official target simulator, pin and verify it, then run real 48-month/recovery/replay/multiseed acceptance. |
| Quant official/target data | NOT_AVAILABLE | No designated source, license, cutoff or immutable snapshot receipt is present. | Approve the source and license, create a hashed point-in-time snapshot, then run real no-lookahead/backtest acceptance. |
| openJiuwen local runtime | LOCAL_RUNTIME_SMOKE_PASS_ONLY | Exact `0.1.16` wheel identity and dependency closures were tested in isolated Python 3.11/3.12/3.13 environments; an upstream credential-free TeamRuntime example passed. This is not governed MIS provider acceptance. | Bind a governed real provider and execute through the MIS runtime adapter with exact Run/Artifact/receipt readback. |
| JiuwenSwarm | DESIGN_REVIEWED / IMPLEMENTATION_ABSENT | Official stable target is [`release_0.2.3`](https://github.com/openJiuwen-ai/jiuwenswarm/releases/tag/release_0.2.3), commit [`048945398cc10d10626f6593085c33413af5421e`](https://github.com/openJiuwen-ai/jiuwenswarm/commit/048945398cc10d10626f6593085c33413af5421e), wheel SHA-256 `b0bb02b030e66a5a12c492ff5a06e91c0f9e207d49dce93bcc174a76916c3430`. The reviewed design is `canonical:false`; no sidecar, source-wheel proof, capability v2, signed intent/receipt v3 or governed execution receipt exists. | After human approval, implement the bounded sidecar contract and prove supply chain, Core authority, privacy, fencing, recovery and real readback. |
| Protected repository / remote CI | NOT_RUN_FOR_CURRENT_HEAD | The governed local matrix passed on exact `b1e82d5...`, but no protected remote CI run or protected PR is bound to that object or this documentation successor. | Validate the successor after commit. Only after internal defects close, prepare a protected PR and read back the exact remote checks. |
| Governed production deployment | NOT_ELIGIBLE / NOT_AUTHORIZED | Internal P0/P1/P2 are nonzero; there is no eligible RC, release/tag or deploy receipt. Authorization cannot substitute for internal acceptance. | Complete internal closure first; then prepare one governed deploy action and execute only after the required authorization. |

Hermes and OpenClaw health/readiness are observable, but historical or
preflight health is not Final Pack real-integration acceptance. Raw prompts,
responses, private transcripts, credentials and checkpoint bytes must not enter
Git, MIS evidence or project memory.

No row in this file assigns the overall project a `BLOCKED_EXTERNALLY` state.
The current candidate is **NOT_RELEASED** because internal and external gates
are both open.

The passing `b1e82d5...` local matrix—including dual-Python, Vite, dependency,
1188-file secret, migration/backup/runtime-lock, Private Host/bundle, and
1243-component CycloneDX checks—does not satisfy any real integration row in
this file. This documentation successor has no embedded future self-SHA and
still requires post-commit exact-object validation. Governed deployment and
live production readback remain ineligible or unauthorized.
