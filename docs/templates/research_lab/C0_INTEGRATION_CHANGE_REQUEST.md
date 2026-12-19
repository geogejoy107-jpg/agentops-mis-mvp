# C0 integration change request — Research Lab v1

Current candidate state: **NOT_RELEASED**; `canonical=false`.

Attempt-log read mount: `MOUNTED`.

Status: CONDITIONALLY SATISFIED ON INT-002. Owner: C0. Shared HTTP/AppShell routing
and authenticated Core references are present; project/experiment CRUD write
paths execute through ResearchService/Core. Shipped CLI delegation now uses the
same authenticated Research HTTP routes.

Shared CLI mount: `MOUNTED` for exactly `read` and `execute`; the manifest's six
domain parser declarations are not additional shipped AgentOps subcommands.
Standalone domain parser: `NOT_SHIPPED_AS_AGENTOPS_SUBCOMMAND`.

Exact attempt logs are mounted. Advanced write mount:
`CONFIGURATION_DEPENDENT`; settings and health are authoritative and return the
exact `mounted_write_operations` inventory. Exactly 15 advanced write operation
contracts are declared; that declaration count is not a mount count. Runtime,
literature, migration and
`attempts/execute` handlers are counted only when their complete configured
authority and dependencies are present.
Authenticated browser coverage now passes for the bounded
read/degraded-health UI.

Contract base: `1bce8f9e0312df9a29635a6988b62cd297b1ab14`.
Reviewed C0 implementation dependency: `aa667fcc012a5eed4a6e823741d8867f750417a1`.
Research constructs C0's exported `TemplateEntrypointRegistry`, registers
trusted startup handlers and executes `mount_manifest`. INT-002 also mounts the
shared HTTP/AppShell surface and bounded read adapter. Settings, approvals,
candidate memory and runtime health are mounted; settings and health, rather
than this document, authoritatively report `mounted_write_operations`.
Project/experiment CRUD is
mounted separately through ResearchService/Core. The `attempts/execute`
production composition now includes a hardened pinned client, an exact
read-only producer capability probe, operator-bound independent signer epoch,
and an append-only signed Core launch snapshot before first effect. It remains
unavailable with truthful 503 when those external settings are absent, as they
are in this environment.
The local supervisor terminal consumer is a fail-closed contract only: C0 must
provision a protected producer and separately controlled signing key before it
can be mounted as runtime capability. The supervisor identity/key epoch is
bound before launcher release, and executions carrying that binding cannot use
the ordinary terminal-finalize path. A same-UID JSON/HMAC sidecar is not a
trusted producer.

Required before integration can pass:

1. Mount `ResearchAPI.dispatch` under the shared authenticated server route and construct `CoreRefs` only from the authenticated MIS session or machine identity.
2. Retain exact attempt logs and the conditional `attempts/execute` production
   composition; provision its protected producer and independent trusted signer
   externally, without descriptors or fallback success. The mounted local
   `attempts/reconcile` handler is exact-scope, no-replay and no-signal; identity
   reclaim remains explicitly `supervision_deferred` and is not a durable-supervisor
   claim. The mounted local BDCI builder does not publish externally. The mounted
   Crossref search, when listed in `mounted_write_operations`, is read-only
   externally, persists only a safe metadata projection, and atomically binds
   Core Artifacts to the operation receipt. Runtime dispatch, when its purpose
   and provider composition make it effective, derives the complete request
   from Core event/Artifact/team/Run state, atomically consumes signed
   permission/Approval/PreparedAction authority with the durable start intent
   and only reconciles after first use. Migration apply/restore are likewise
   absent unless the complete migration purpose set is configured.
3. Keep the passing authenticated bounded-read/degraded-health and project/experiment CRUD flow; add advanced action/error/recovery coverage once those handlers are composed.
4. Retain the shipped `agentops template research-lab read|execute` delegation
   to the same authenticated HTTP operations adapter; keep Core authority out
   of caller payloads and preserve bounded regular-file input handling.
5. Implement `ResearchCorePort`, `CoreMigrationTransactionPort`, `CoreRuntimeDomainPort`, export/citation evidence ports and transactional outbox calls over MIS Core with exact workspace/project/Run readback.
6. Run cross-template isolation, install/upgrade/rollback/uninstall and real runtime regression at the exact integration head.
7. The domain `register_with_sdk` now registers repositories, workflows, teams,
   skills, tools, policies, evaluators, UI, reports, API routes, CLI commands,
   fixtures, testing hooks and exporters. C0 must reject partial registration and
   read back all declarations before activation.
8. C0 receipt implementations must produce canonical, MIS-Core-authoritative,
   cryptographically signed, purpose-separated receipts with Audit IDs, trusted
   key IDs, rotation/revocation support and every binding required by the C1
   adapters. Signing material must remain outside caller/domain payloads. A
   truthy or merely 64-hex receipt hash is insufficient.
9. Runtime start/resume readback must attest the complete receipt document; a
   completed resume must also attest atomic domain output and outbox commit.
   Migration LifecycleReceipt readback requires its own document attestation.
   Local request hashing and receipts now bind exact output schema mappings and
   versions, and durable start/resume intents make ambiguous provider calls
   reconcile-only. Their mounts remain configuration-dependent, and C0 must
   compose the governed runtime authority and real pinned provider before any
   external readiness claim.
10. Register and read back all 41 concrete API method/path declarations; mount
    the React extension with real popstate/deep-link navigation browser tests.
11. Governed packaging must stamp `provenance.source_commit` from the exact
   reviewed commit and recompute manifest integrity before signing. The all-zero
   source commit in this staged candidate is an intentional non-promotable
   placeholder.
12. Inject C0's `TrustedCoreReceiptVerifier` (or another implementation of the
   same opaque verifier port) into every Research domain adapter. Receipts use
   exactly `payload`, `proof`, and `receipt_hash`; proof purposes follow C0's
   lowercase dot/hyphen grammar, for example
   `research.execution-authorization.v1`. The domain never receives a private
   key or signing callback.
13. Mount only the 16 `authority: template_domain` repositories. The 16
   `mis_core_reference` declarations remain reference metadata and must never
   be registered as domain repositories. Register memory policy ID
   `research_lab.memory_policy.default` with candidate-only/shared-deny fields.
14. Remote launch reconciliation must issue purpose
    `research.remote-launch-reconciliation.v1` receipts signed by a non-revoked
    C0 trust-store key and exactly bind attempt ID, operation, request hash,
    authorization receipt hash, admission receipt hash, target snapshot hash,
    running state, PID and process-start identity.
15. A durable Local supervisor must run outside Worker lifetime, own process
    wait status, keep its signing key outside Worker/target reach, and emit the
    exact pre-bound `research.local-supervisor-terminal.v1` envelope. C0 must
    expose the protected producer/key-custody/runtime status separately from
    the already implemented consumer contract and keep health unavailable
    until real Worker-restart acceptance passes.

Until the remaining items are implemented and independently verified, the
partial INT-002 mount is not a claim of governed-operation or product
availability. The candidate remains **NOT_RELEASED** and `canonical=false`.
