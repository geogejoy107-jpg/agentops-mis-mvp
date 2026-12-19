# API and CLI contract

Current candidate state: **NOT_RELEASED**; `canonical=false`.

API contract: `career-api/v1`. The Career domain package declares these typed
handler descriptors under `/api/v1/templates/career_sim`, and the shared
Template SDK validates their registration. That declaration does not mean the
shared server mounts every handler:

- `GET /profiles/{profile_id}`
- `POST /episodes`
- `GET /episodes/{episode_id}/observation`
- `POST /episodes/{episode_id}/resume`
- `POST /episodes/{episode_id}/actions/prepare`
- `POST /episodes/{episode_id}/steps`
- `POST /episodes/{episode_id}/replay`
- `POST /episodes/{episode_id}/memory`
- `POST /benchmarks`
- `GET /surfaces/{surface}`
- `GET /health`
- `POST /outbox/reconcile`
- `GET /episodes/{episode_id}/report`
- `POST /episodes/{episode_id}/submission`

`GET /profiles/bdci_2026_career` resolves the official profile with
`simulator_version=NOT_AVAILABLE` until an exact official composition is
configured. `GET /profiles/career_reference_v1` resolves the deterministic
offline reference profile. The two identities are never interchangeable, and
episode creation with the unavailable official profile fails closed rather
than falling back.

The current shared-server integration serves profile, health, and
`home`/`episodes`/`runtime-health` surfaces. The three surfaces require a bound
active human account and fresh C0-signed identity, permission-authority and
authorization receipts. Missing signing/trust configuration, inactive or
cross-workspace accounts fail closed. Episode-bound surfaces and every POST
remain typed unavailable until their Core relationship, PreparedAction,
runtime, memory and transactional-outbox adapters are mounted.

The Career manifest declares profile validate, episode create, observe, step,
resume, replay, benchmark, health, backup, outbox reconcile, governed report
read and official submission export descriptors below `agentops template
career`. Those are domain declarations for a future shared dispatcher, not
proof that the installed AgentOps CLI exposes the subcommand.

Shared CLI mount: `NOT_MOUNTED`.

The current shared parser has no `agentops template career` command. Shared C0
runtime would own transport/auth/session handling once that mount is completed;
domain handlers require a `PermissionContext` and a matching workspace. Route
registrations contain callables when bound to a service, and the React client
performs actual same-origin reads. Shared POST mount: `NOT_MOUNTED`; Career POST
paths remain fail-closed with HTTP 503 until the production Core ports and
domain-intent authority are composed.
The client resumes via POST, renders pending human approval as recoverable,
resolves profiles through the host adapter, and explicitly defaults local
creation and benchmarks to `career_reference_v1` rather than disguising a
reference payload as BDCI. Surface handlers project distinct persisted models per page.
The report endpoint always rebuilds from workspace-scoped persisted state and
receipts. Official submission export additionally requires Admin permission and
a fresh, exact MIS Core terminal-acceptance readback. The UI exposes both
operations; a typed receipt input is mandatory for official export. Direct
mapping helpers remain unable to promote official acceptance.

Production registration uses
`templates.career_sim.integration:mount_career_template`. It binds these
handlers and CLI operations through the frozen Template SDK. INT-002 invokes
the shared AppShell and signed home/episodes/runtime-health reads. Episode-bound
and mutation routes plus the shared CLI mount remain internal integration
gates. Fresh-DB HTTP 200 and authenticated Playwright read UI pass on exact
`a66d9a87...`; runtime health remains 503/degraded with false success omitted.
Existing grants fail closed after disable, uninstall, registry drift or
frozen-manifest drift on every resolution.

Stable Career errors include invalid action/allocation, state conflict,
duplicate conflict, future access denied, permission/workspace denial,
simulator unavailable/incompatible/timeout, hash/replay mismatch, migration and
backup failures, and cost budget exhaustion. Errors never become success
receipts.
