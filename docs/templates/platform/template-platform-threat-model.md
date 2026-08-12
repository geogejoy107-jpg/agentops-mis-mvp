# Template Platform v1 Threat Model

## Executive summary

The highest-risk themes are cross-workspace authorization drift, forged approval/runtime/verification receipts, and unsafe execution-provider boundaries. The shared AppShell and typed API reduce browser-origin risk, while exact action-hash binding, Core-scoped adapters, bounded JSON, deterministic receipts, and false-success denial reduce integrity risk. Residual production risk remains high until HTTPS/reverse-proxy assumptions, trusted signature stores, rate limiting, and real openJiuwen/SSH/Slurm provider deployments are independently verified.

## Scope and assumptions

In scope: `template_runtime/**`, Template Platform routes in `server.py`, `agentops_mis_cli/agentops.py`, Template UI integration under `ui/start-building-app/src/app/**`, dependency locks, and platform tests/docs. General MIS workflows outside Template routes, developer worktrees, test fixtures, external openJiuwen internals, SSH hosts, Slurm clusters, official Career simulator, and official Quant datasets are modeled only as external boundaries.

Assumptions pending owner confirmation:

- Production may be exposed through an HTTPS reverse proxy; direct public HTTP binding is not acceptable.
- Workspaces are mutually distrusting tenants; project/run/template isolation is required within each workspace.
- Human browser sessions and machine Agent Gateway tokens remain separate identities with least-privilege scopes.
- Runtime outputs are integrity-sensitive; raw prompts, raw responses, credentials, and private transcripts must not enter committed or durable template state.
- Official verifier keys and runtime-provider trust metadata will be provisioned outside the repository and support revocation/readback.

Open questions that materially affect ranking: Is the production API internet-reachable or private-network only? What regulated/PII data can Artifact references resolve to? Which operator owns verifier-key rotation and incident response?

## System model

### Primary components

- Browser AppShell: React/Vite UI with same-origin API enforcement and CSRF-bearing human sessions (`ui/start-building-app/src/app/data/liveApi.ts:sameOriginApiBase`).
- HTTP/API server: Python `ThreadingHTTPServer`, bounded JSON parser, human/session checks, machine token scopes, security headers, and Template route dispatch (`server.py:parse_json_body`, `server.py:Handler`).
- Template Platform: registry, lifecycle, migration, receipts, metrics, and shared transactional outbox in SQLite (`template_runtime/platform.py:TemplatePlatformService`).
- Runtime boundary: pinned openJiuwen adapter with lifecycle receipts and fail-closed compatibility checks (`template_runtime/openjiuwen_runtime.py:OpenJiuwenRuntimeService`).
- Operator/Agent CLI: HTTP client and governed Template lifecycle/runtime commands (`agentops_mis_cli/agentops.py:build_parser`).
- External providers: openJiuwen, SSH/Slurm execution, official simulator/data verifiers, and artifact stores; these are untrusted until exact receipt/readback validation.
- Build/release tooling: exact npm lock, openJiuwen wheel/source lock, deterministic CycloneDX SBOM, unit/security/browser checks (`ui/start-building-app/package-lock.json`, `template_runtime/openjiuwen-lock-v1.json`, `scripts/generate_template_sbom.py`).

### Data flows and trust boundaries

- Browser → API Server: cookies, CSRF token, JSON commands over same-origin HTTP/HTTPS. Human session validation, origin/CSRF checks, bounded `Content-Length`, CSP, and response headers apply; deployment TLS remains an assumption (`server.py:parse_json_body`, `server.py:Handler.end_headers`).
- Machine Agent → Agent Gateway/Template API: bearer token, workspace/agent identity, scoped reads/writes. Template reads require `templates:read`; writes require `templates:write`, then route-level workspace/action checks (`server.py:VALID_AGENT_GATEWAY_SCOPES`, `server.py:Handler.do_GET`, `server.py:Handler.do_POST`).
- API Server → SQLite: Core authority references, lifecycle state, receipt hashes, runtime references, outbox envelopes. Parameterized SQL and transactions are used; one process-local SQLite file is an availability boundary (`template_runtime/platform.py`).
- Template Platform → MIS Core: Run, PreparedAction, Approval, Artifact, Audit, Identity and Permission readback. Exact workspace/run/action-hash relationships must be verified before mutation (`template_runtime/api.py:_require_core_runtime_scope`).
- Runtime Adapter → openJiuwen/provider: bounded RuntimeRequest and control calls; provider results cross back as reference-only structured receipts. Exact version/provider/model/policy and no raw prompt/response storage are required (`template_runtime/openjiuwen_runtime.py`).
- Domain Template → Core Outbox: versioned event envelopes within the caller transaction. Domains receive the injected shared adapter and must not create independent Core-like event ledgers (`template_runtime/outbox.py:CoreTransactionalOutboxAdapter`).
- Operator → Registry/Migration: manifest/profile files and lifecycle commands via CLI/API. Schema/integrity checks, controlled registry URI, action hash, approval, backup, readback and receipt gates apply (`template_runtime/adapters.py`, `template_runtime/migration.py`).
- Build Environment → Release Artifact: npm packages and optional openJiuwen wheel are selected by exact locks/hashes; SBOM generation is deterministic but release signing and CI provenance remain external (`scripts/generate_template_sbom.py`).

#### Diagram

```mermaid
flowchart LR
  U["Human Browser"] --> S["API Server"]
  A["Machine Agent"] --> S
  C["Operator CLI"] --> S
  S --> P["Template Platform"]
  P --> D["SQLite Core State"]
  P --> O["Core Outbox"]
  P --> R["Runtime Adapter"]
  R --> J["openJiuwen Provider"]
  R --> X["External Executors"]
  P --> V["Official Verifiers"]
  B["Build Environment"] --> L["Release Artifact"]
```

## Assets and security objectives

| Asset | Why it matters | Security objective (C/I/A) |
|---|---|---|
| Workspace/project/run relationships | Prevent cross-tenant reads and writes | C/I |
| PreparedAction and Approval bindings | Gate privileged lifecycle/runtime effects | I |
| Runtime and official verification receipts | Prevent mock/fixture results becoming production evidence | I |
| Artifact/checkpoint references | May resolve to private research, models, reports, or datasets | C/I/A |
| Provider credentials and machine tokens | Permit external compute and MIS writes | C/I |
| Lifecycle, migration, backup and installation state | Determines which code/profile is active and recoverable | I/A |
| Audit/outbox chain | Supports detection, replay, accountability, and evidence closure | I/A |
| Dependency locks, SBOM and release commit | Prevent supply-chain substitution | I |
| Runtime budgets and cost metrics | Bound financial and compute consumption | I/A |

## Attacker model

### Capabilities

- Remote unauthenticated caller can reach exposed HTTP endpoints if deployment permits.
- Authenticated low-privilege human or compromised machine token can send arbitrary bounded JSON and enumerate only its granted workspace scope.
- Malicious/compromised runtime, SSH/Slurm bridge, simulator, dataset source, or structural verifier can return crafted receipts and metadata.
- Malicious template/package author can submit adversarial manifest/profile declarations and dependency metadata.
- Local operator can supply CLI files, environment configuration, and lifecycle IDs; mistakes or stolen credentials are in scope.

### Non-capabilities

- The model does not assume direct database filesystem access, release-key compromise, root access, or ability to rewrite protected Git history.
- It does not assume TLS, proxy, identity-provider, external verifier, SSH host, Slurm scheduler, or openJiuwen internals are secure; those are external dependencies requiring separate verification.
- Test fixtures and developer-only mocks are not production controls and cannot establish official success.

## Entry points and attack surfaces

| Surface | How reached | Trust boundary | Notes | Evidence (repo path / symbol) |
|---|---|---|---|---|
| Template typed API | `/api/v1/templates/**` | Human/machine → server | Read/write scopes and workspace checks | `server.py:Handler.do_GET`, `server.py:Handler.do_POST` |
| JSON request parser | HTTP body | Network → parser | Rejects chunked, invalid, incomplete and oversized bodies | `server.py:parse_json_body` |
| Human AppShell | Browser | Browser → API | Same-origin base, CSRF, CSP; no raw external API base | `ui/start-building-app/src/app/data/liveApi.ts:sameOriginApiBase` |
| External links | UI configuration | Stored value → browser navigation | HTTPS only, loopback HTTP exception | `ui/start-building-app/src/app/security/safeUrl.ts:safeExternalHttpUrl` |
| Agent Gateway tokens | Authorization header | Machine → Core | Explicit scope set and token/session separation | `server.py:agent_gateway_auth_context` |
| Manifest/profile registration | API/CLI JSON file | Package author/operator → registry | Schema, semantic and content hash checks | `template_runtime/contracts.py` |
| Lifecycle/migration actions | API/CLI | Operator → mutable state | Preview, exact Approval, execute-once, backup/readback/receipt | `template_runtime/platform.py:prepare_lifecycle` |
| Runtime controls | API/CLI | Core action → provider | Version pin, state machine, checkpoint/action hash, fail closed | `template_runtime/openjiuwen_runtime.py` |
| Transactional events | Injected port | Domain mutation → Core outbox | Same caller transaction, schema and monotonic run sequence | `template_runtime/outbox.py` |
| CLI file/stdin input | Local shell | Operator filesystem → client | JSON decoding; local file authorization remains operator responsibility | `agentops_mis_cli/agentops.py:read_json_argument` |
| Dependency resolution | `npm ci`, optional wheel | Registry/network → build | Exact lock/integrity hashes and generated SBOM | `package-lock.json`, `openjiuwen-lock-v1.json` |

## Top abuse paths

1. Attacker steals a machine token → calls Template write endpoint → attempts cross-workspace operation IDs → gains tenant state if route/readback checks drift.
2. Malicious provider returns caller-shaped `completed` metadata → runtime/official evaluator accepts self-asserted verification → fixture output is promoted as production evidence.
3. Low-privilege actor prepares benign action → swaps target/checkpoint after Approval → provider executes a different side effect unless exact action hash and consume-once state are enforced.
4. Malicious manifest uses namespace/path/entrypoint ambiguity → SDK loads undeclared implementation → executes outside the installed template boundary.
5. Runtime/provider emits secrets or raw prompts in nested metadata → application logs or stores them → credential/private transcript exfiltration.
6. Domain mutation commits before event append → outbox write fails → evidence ledger diverges from business state and replay cannot repair causality.
7. Upgrade crashes after destructive migration → process-local backup binding is lost → restart cannot restore active state, causing data loss/outage.
8. Build registry serves substituted transitive package → release lacks matching integrity/SBOM/provenance → malicious UI/runtime code reaches production.

## Threat model table

| Threat ID | Threat source | Prerequisites | Threat action | Impact | Impacted assets | Existing controls (evidence) | Gaps | Recommended mitigations | Detection ideas | Likelihood | Impact severity | Priority |
|---|---|---|---|---|---|---|---|---|---|---|---|---|
| TM-001 | Compromised human/session or machine token | Valid credential with some workspace access | Substitute foreign project/run/operation/receipt IDs | Cross-tenant disclosure or mutation | Workspace relationships, artifacts, lifecycle state | Workspace checks and dedicated scopes (`server.py:VALID_AGENT_GATEWAY_SCOPES`; `template_runtime/api.py`) | Relationship checks can regress as new domain routes mount | Centralize Core relationship verifier; negative tests for every read/write route; default deny missing refs | Alert on repeated 403/404 foreign-ID probes and actor/workspace mismatches | medium | high | high |
| TM-002 | Malicious runtime/verifier/provider | Provider or verifier is structurally injectable | Self-assert verified/completed and bind arbitrary output | False official success, corrupted research/reporting | Runtime/official receipts, release evidence | Exact openJiuwen pin, fail-closed state/output refs, receipt hash (`openjiuwen_runtime.py`) | External trust store/signature/revocation is deployment-dependent | Require trusted verifier identity, signed canonical payload, revocation, request/provider/model/policy/output hash and Core readback | Metric and alert for unknown verifier IDs, hash mismatch, revoked key, impossible zero-cost completions | high | high | critical |
| TM-003 | Authenticated actor | Can prepare and request approval | Replay or alter action/checkpoint after approval | Unauthorized external write or runtime resume | Approvals, compute, artifacts | Action hash, Run/Audit binding, consume-once resume (`platform.py`; `openjiuwen_runtime.py`) | Multi-process races need integration stress testing | Use database conditional update/unique consumption receipt; verify approval and PreparedAction relation on every resume | Alert on second consume, mismatched hash, stale revision and failed state transition | medium | high | high |
| TM-004 | Malicious package/template author | Can submit registry package/profile | Namespace collision, executable/path drift, untrusted declaration | Code execution or cross-template data access | Host, templates, Core state | Strict SDK declaration matching and controlled registry URI (`sdk.py`; `adapters.py`) | Signature-trust store and sandboxed package execution not yet production-proven | Verify signed package provenance; unpack in isolated directory; exact entrypoint hashes; sandbox executors | Audit package identity/hash changes and unexpected entrypoint resolution | medium | high | high |
| TM-005 | Provider/package/request author | Can place nested sensitive values in metadata | Cause raw secrets/prompts to persist in receipt/log/error | Credential and transcript disclosure | Credentials, private prompts/artifacts | Recursive provider result rejection, secret scan, bounded summaries (`openjiuwen_runtime.py`; `scripts/secret_scan_smoke.py`) | Generic server logs and new adapters may add unsafe fields | Central redaction at log/receipt boundary; structured allowlists; fuzz nested encodings; prohibit raw response columns | Secret-pattern monitor with values redacted; schema violation counter | medium | high | high |
| TM-006 | Fault or malicious domain adapter | Business write and event append can fail separately | Commit business state without Core event or duplicate Core outbox | Unreplayable/audit-incomplete state | Outbox, audit, domain integrity | Shared injected caller-transaction adapter (`outbox.py`) | Domain implementations can still create forbidden private tables | CI schema audit forbidding domain outbox tables; fault injection around every mutation; Core-owned DB transaction handle | Compare domain revision count with event sequence and alert on gaps | medium | high | high |
| TM-007 | Crash, disk fault, buggy migration | Approved upgrade/rollback in progress | Lose process-local backup/transaction or accept changed checksums | Data loss, prolonged outage | Installation/migration state | Persisted checksum plan, independent backup, restart-safe adapter/readback (`migration.py`; `platform.py`) | SQLite backup durability and disk-full behavior need deployment tests | WAL/fsync policy, off-host encrypted backup, disk-full/kill -9 restore drills, signed migration artifacts | Alert failed migration without unrestored backup and readback mismatch | medium | high | high |
| TM-008 | Remote caller | API internet reachable | Oversized/slow/high-rate requests exhaust threads/SQLite locks | Availability loss | API, database, runtime controls | Bounded JSON and request timeouts in clients (`server.py:parse_json_body`) | No repository-proven edge rate limiter; ThreadingHTTPServer is not hardened ingress | Require reverse proxy limits, connection/timeouts, concurrency caps, per-token quotas; production WSGI/ASGI migration | Monitor active connections, 4xx/5xx, DB busy time, queue depth | medium | medium | medium |
| TM-009 | Dependency registry/build compromise | Build fetches dependencies | Substitute transitive package or wheel | Release compromise | UI/runtime, release artifact | Exact npm integrity, wheel SHA-256/source commit, deterministic 503-component SBOM including the bounded 148-package Python platform-resolution candidate (`generate_template_sbom.py`) | Python resolution remains Darwin arm64/CPython 3.11-only and non-installable; CI attestation, release signing and registry mirror not local | Generate Linux and supported-Python installable locks, hermetic/allowlisted build, Sigstore/SLSA attestation, signed tag, SBOM verification at deploy | Diff lock/SBOM, alert new registries or integrity changes | low | high | medium |
| TM-010 | Malicious stored URL/config | Controls external link or API base | Navigate to credential-harvest site or send API requests cross-origin | User compromise/data leak | Browser session/user | Same-origin API base, HTTPS/loopback URL allowlist, noopener/noreferrer (`liveApi.ts`; `safeUrl.ts`) | Callback allowlists beyond current Star Office link need uniform enforcement | Reuse single safe URL utility; validate server-side callbacks; forbid embedded credentials/private hosts | CSP reports and audit rejected URL schemes/hosts without storing full sensitive URLs | low | medium | low |

## Criticality calibration

- Critical: feasible false official success that can drive release/customer decisions; unauthenticated RCE; broad cross-workspace compromise.
- High: authenticated cross-workspace mutation; forged approval/runtime receipt; persistent secret disclosure; unrecoverable migration loss; domain/outbox integrity split.
- Medium: targeted API/SQLite denial of service; supply-chain compromise requiring build-registry control; partial non-secret metadata leak.
- Low: blocked unsafe external navigation; noisy invalid-input probes; UI-only information exposure without tenant data.

The rankings depend most on internet exposure, workspace mutual distrust, artifact sensitivity, and whether verifier/provider keys are independently administered.

## Focus paths for security review

| Path | Why it matters | Related Threat IDs |
|---|---|---|
| `server.py` | HTTP parsing, session/token auth, scopes, CSRF, routing and security headers converge here | TM-001, TM-003, TM-008 |
| `template_runtime/api.py` | Core relationship and workspace readback gates every Template API action | TM-001, TM-003 |
| `template_runtime/platform.py` | Lifecycle transactions, receipts, migration state, permissions and outbox authority | TM-003, TM-006, TM-007 |
| `template_runtime/openjiuwen_runtime.py` | Untrusted provider results, state transitions, costs and approval resume | TM-002, TM-003, TM-005 |
| `template_runtime/contracts.py` | Manifest/profile/event schema and namespace integrity | TM-004, TM-006 |
| `template_runtime/sdk.py` | Declared implementation registration boundary | TM-004 |
| `template_runtime/adapters.py` | Concrete registry/lifecycle frozen-port binding | TM-001, TM-003, TM-004 |
| `template_runtime/migration.py` | Restart recovery and transaction/readback receipt binding | TM-007 |
| `template_runtime/outbox.py` | Same-transaction Core event integrity | TM-006 |
| `agentops_mis_cli/agentops.py` | Local files/env and governed lifecycle/runtime commands | TM-003, TM-004 |
| `ui/start-building-app/src/app/data/liveApi.ts` | Browser auth/CSRF and same-origin API boundary | TM-001, TM-010 |
| `ui/start-building-app/src/app/security/safeUrl.ts` | External navigation validation | TM-010 |
| `template_runtime/openjiuwen-lock-v1.json` | Runtime source/wheel trust anchor | TM-002, TM-009 |
| `ui/start-building-app/package-lock.json` | Transitive UI supply chain | TM-009 |
| `scripts/generate_template_sbom.py` | Release dependency inventory completeness and determinism | TM-009 |

Quality check: all discovered Template HTTP, browser, CLI, registry, migration, runtime, event and build entry points are covered; every named trust boundary maps to at least one threat; runtime controls are separated from tests/build tooling; the owner's non-response window is explicitly handled through conservative assumptions and open questions.
