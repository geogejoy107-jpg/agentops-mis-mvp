# Template Platform v1 Security Review

Current candidate state: **NOT_RELEASED**; `canonical=false`.

Scope: C0 Template Platform authority/runtime, Python stdlib HTTP/SQLite
composition, Research execution and receipt paths, Career/Quant shared mounts,
Private Host packaging, and React/Vite Template surfaces. This review records
current posture and retained history; it is not release approval.

## Current candidate security posture

| Lane | Current security decision | Open security condition |
| --- | --- | --- |
| C0 shared authority/runtime | `INTERNAL_REMEDIATION_REQUIRED` | Four P1 findings remain: stale or malformed authority/TOCTOU; terminal-Run acceptance; forgeable self-hash lifecycle receipts; and caller-controlled unfrozen route/profile/provider/model/budget values. Plans `plan_2764a098a5556d6a` and `plan_5fbb3fb4cd331b9d` require human approval, execution, exact tests, and independent review. |
| C1 Research | `INTERNAL_REMEDIATION_REQUIRED` | Rejected candidate `1caf25539...` exceeded the SQLite deadline, misclassified Crossref timeout, and used fixed OpenSSL subprocess timeouts instead of one absolute deadline. Plan: `plan_3a3561b8ccc3188a`. |
| C2 Career/shared writes | `SOURCE HARDENING APPROVED`; `SHARED P0 OPEN`; `INTEGRATION_PENDING`; `NOT_RELEASED` | Exact C2 source successor `2181e9c...` independently closed the four findings from rejected `16751a53...`: helper/service global-disable enforcement, production provenance plus fresh C0 health reverification, terminate→bounded-join→kill→bounded-join with final liveness proof, and exact replay keys with service-owned truth written last. This source-scope approval does not close the four shared P0 prerequisites or final integrated-object review. Official acceptance/export remains disabled and mutable-filesystem atomic verify-and-execute is not claimed. |
| C3 Quant | `INTERNAL_REMEDIATION_REQUIRED`; fail closed | Rejected candidate `1af116dc...` used an external verifier weaker than its builder and leaked Python exceptions for malformed nested JSON. Plans: `plan_198ba4586b02bdbe` and preparation-only `plan_4c41846f689ae9b5` after approval. |
| JiuwenSwarm | `DESIGN_REVIEWED / IMPLEMENTATION_ABSENT / RUNTIME_UNAVAILABLE` | The `canonical:false` design does not prove source-wheel correspondence, sidecar isolation, Core authority, privacy, fencing, recovery, or real execution/readback. |
| Private Host/CI | `PASS_LOCAL_EXACT_OBJECT` on `b1e82d5...`; remote CI not run | The governed exact-object matrix passed Private Host consumer, bundle, dual-Python, migration, backup, runtime-lock, secret, dependency, and SBOM gates locally. This documentation successor still needs post-commit exact-object validation; protected remote CI remains `NOT_RUN`. |
| Overall | `NOT_RELEASED` | Internal severities are nonzero, so overall `BLOCKED_EXTERNALLY` is ineligible. No merge, tag, signing, deployment, health/version readback, or final receipt is authorized or proven. |

No shell invocation or caller-controlled executable/package URI is accepted.
Template Runtime does use fixed-argv OpenSSL subprocesses and bounded
operator-owned key/trust paths; these remain reviewed attack surfaces. Research
execution gateways also remain security-sensitive process boundaries and may not
be treated as safe merely because local fixtures pass. The current Research
deadline rejection specifically requires one absolute deadline across SQLite,
network, signature, and replay work.

Current defensive boundaries that remain required:

- Current release authority reads the exact matrix and defect ledger through a
  component-by-component no-follow file-descriptor walk, accepts only regular
  UTF-8 files no larger than 1 MiB, and fails closed on final-component or
  parent-directory symlinks, non-regular files, and size growth. The authority
  smoke now covers 120 cases on both Python 3.11 and 3.14, including those
  filesystem attacks; the real candidate remains `NOT_RELEASED` with the exact
  seven current defect IDs.
- Branch-protection evidence bounds successful payloads to 1 MiB, reduces
  HTTP-error bodies and exceptions to fixed diagnostics, rejects failed `gh`
  token reads, and fails closed on missing credentials, network failure,
  non-object payloads, and oversized responses. Its 30-case offline contract
  passes on Python 3.11 and 3.14; protected remote evidence is still absent.
- Runtime provider results containing raw prompt, response, secret, or token
  fields fail closed and those values are not persisted.
- Browser API traffic is same-origin; state-changing Human requests remain bound
  to Core Session/CSRF controls. Machine routes derive workspace/actor from
  verified auth context rather than request payload.
- Career/Quant shared POST routes return typed 503
  `template.production_core_ports_unavailable` with `canonical=false` and false
  success omitted until the shared P0 prerequisites close.
- Live grant resolution rechecks registry validation, compatibility,
  deployment-mode signature policy, frozen-manifest identity, and current trust
  revocation. In `private_host` and `production`, missing or revoked trust fails
  closed. Manifests must be JSON mappings no larger than 256 KiB with at most 256
  permission declarations.
- The existing `openjiuwen==0.1.16` adapter evidence and JiuwenSwarm
  `release_0.2.3` design are separate generations; neither is current governed
  runtime security acceptance.
- The governed exact-object local matrix on
  `b1e82d5edf79a2fe000d6ff1b3e8731fdf8c26d2` scanned 1188 tracked files with
  zero secret findings. Offline `npm ci` added 285 packages and audited 286
  with zero known vulnerabilities. Migration rollback/restore, backup/restore,
  runtime-lock, Private Host consumer, and bundle gates passed. Its external
  local CycloneDX 1.5 SBOM contains 1243 components and has SHA-256
  `46e3df76a88b0a8916de1ce6abecb17903894aece7ce76a5e0398778c3b1851f`.
  These results are exact-object local evidence, not remote CI, deployment,
  live integration, signing, or release evidence. This documentation successor
  must be validated after commit and does not claim a future self-SHA.

## Retained historical exact-object evidence

Exact object `1ba58e558a78bde24f00e768bc7c89fead226070` received
independent `APPROVE`, P0=0/P1=0/P2=0 for that object only. It recorded a
1169-file zero-finding security scan, zero npm vulnerabilities, a strict targeted
suite of 35 tests per interpreter, and a full matrix of 419 tests/two skips per
interpreter (838/four skips total). This history does not attest later authority,
Research, Quant, JiuwenSwarm, packaging, documentation, or workflow changes.

Ancestor `2d3501b9c86ccbe7e375967787d9bc15c244a513` streamed canonical
Audit verification through a cursor with O(1) application memory and unchanged
tamper-detection semantics. Successor
`87a95d9d7a8ae87aa2dd91c9e155584a03f4522a` added a streaming-only
regression. Exact historical object
`1ba58e558a78bde24f00e768bc7c89fead226070` explicitly began a
transaction when none existed, pinning canonical chain and head to one SQLite
snapshot with WAL concurrent-append coverage.

### Historical executive summary

The exact-object review found no P0/P1/P2 for its frozen scope. Server
authorization, workspace scope, exact action binding, Artifact integrity,
migration restore, and runtime approval had negative tests. Browser API traffic
was same-origin and state-changing requests inherited the existing CSRF flow.
These are historical exact-object findings, not current-head closure.

### Historical closed findings

#### SEC-001 — High — machine Template routes needed explicit authorization

Template API/CLI traffic now uses the dedicated `templates:read` and
`templates:write` Agent Gateway scopes. Global keys, scoped tokens and sessions
still go through Core authentication; workspace and actor come from the verified
context. Human browser paths remain subject to Core session and CSRF controls.

#### SEC-002 — Medium — configurable browser destinations were not constrained

The live API base now must resolve to the current origin. Configured external
Star Office links pass a strict HTTPS allowlist, with HTTP accepted only for
loopback development. Invalid links remain hidden; external windows use
`noopener,noreferrer`.

#### SEC-003 — Medium — production app responses lacked visible browser headers

The stdlib server now sends CSP, `nosniff`, anti-framing, no-referrer and a
restrictive Permissions Policy. Scripts and network connections are same-origin.
`style-src 'unsafe-inline'` is a documented compatibility exception for the
existing React inline-style design system; `unsafe-eval` and inline scripts are
not allowed.

#### SEC-004 — High — failed migration could lose its own backup

Migration backups now commit before the mutable transaction. Plans bind direct
migration IDs and checksums; readback and receipt hashes persist. Restore requires
the original approved action/Run/Audit and is single-use. Tests force an apply
failure and verify that the backup survives and restores exact pre-state.

### Historical reviewed non-findings and boundaries

- No shell invocation or caller-controlled executable/package URI was accepted.
  The reviewed implementation did use fixed-argv OpenSSL subprocesses and
  bounded operator-owned key/trust paths; those were and remain attack surfaces.
- Runtime provider results containing raw prompt/response/secret/token fields
  fail closed and those values are not persisted.
- The shared chart helper contains a static CSS-string React escape hatch, but
  it has no current call sites and no demonstrated untrusted input path. It must
  be re-reviewed before accepting dynamic chart configuration.
- The CSP header is emitted by the included server. Any alternate CDN/edge must
  preserve or strengthen it; runtime-header verification remains a release gate.
- `recharts` 2.x reports an upstream maintenance deprecation but no current npm
  vulnerability. A version-3 migration is backlog work and must not be performed
  blindly during release freeze.
- Real openJiuwen, SSH/Slurm, official simulator/data and production deployment
  acceptance remain external evidence gates; no mock or fixture can satisfy them.
