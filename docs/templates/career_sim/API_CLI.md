# API and CLI contract

API contract: `career-api/v1`. The shared Template SDK mounts these typed
handlers under `/api/v1/templates/career_sim`:

- `POST /episodes`
- `GET /episodes/{episode_id}/observation`
- `POST /episodes/{episode_id}/steps`
- `POST /episodes/{episode_id}/replay`
- `GET /health`

The shared authenticated CLI registers profile validate, episode create,
observe, step, resume, replay, benchmark, health and backup commands below
`agentops template career`. Shared C0 runtime performs transport/auth/session
handling; domain handlers require a `PermissionContext` and a matching
workspace.

Stable Career errors include invalid action/allocation, state conflict,
duplicate conflict, future access denied, permission/workspace denial,
simulator unavailable/incompatible/timeout, hash/replay mismatch, migration and
backup failures, and cost budget exhaustion. Errors never become success
receipts.
