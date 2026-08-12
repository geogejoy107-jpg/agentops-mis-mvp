# API and CLI contract

API contract: `career-api/v1`. The shared Template SDK mounts these typed
handlers under `/api/v1/templates/career_sim`:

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

The shared authenticated CLI registers profile validate, episode create,
observe, step, resume, replay, benchmark, health, backup, outbox reconcile,
governed report read and official submission export commands below
`agentops template career`. Shared C0 runtime performs transport/auth/session
handling; domain handlers require a `PermissionContext` and a matching
workspace. Route registrations contain callables when bound to a service; CLI
commands invoke named API operations; the React client performs actual
same-origin requests and prepares governed mutations before submitting them.
The client resumes via POST, renders pending human approval as recoverable,
resolves profiles through the host adapter, and never hard-codes a reference
BDCI payload. Surface handlers project distinct persisted models per page.
The report endpoint always rebuilds from workspace-scoped persisted state and
receipts. Official submission export additionally requires Admin permission and
a fresh, exact MIS Core terminal-acceptance readback. The UI exposes both
operations; a typed receipt input is mandatory for official export. Direct
mapping helpers remain unable to promote official acceptance.

Production registration uses
`templates.career_sim.integration:mount_career_template`. It binds these
handlers and CLI operations through the frozen Template SDK. C0 still owns the
actual shared router/AppShell invocation and integration browser gate.

Stable Career errors include invalid action/allocation, state conflict,
duplicate conflict, future access denied, permission/workspace denial,
simulator unavailable/incompatible/timeout, hash/replay mismatch, migration and
backup failures, and cost budget exhaustion. Errors never become success
receipts.
