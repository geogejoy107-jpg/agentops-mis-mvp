# Historical Commercial Handoff Catalog Acceptance

> Status: **HISTORICAL_PROJECT_EVIDENCE**.
> This acceptance preserves a read-only historical component-catalog packet. It
> does not publish current lane status, queue, or next generator. Current
> candidate state: **NOT_RELEASED**; current release truth, defects, decisions,
> and executable backlog come from
> `docs/templates/platform/EXACT_RELEASE_ACCEPTANCE_MATRIX_V1.md`,
> `docs/templates/platform/DEFECT_LEDGER_V1.md`, and
> `docs/templates/platform/DECISIONS_AND_BACKLOG_V1.md`.

## Scope

This historical slice implemented a read-only handoff packet for the old
commercial migration clean-room plan. The retained command now reports only a
historical lane/component catalog plus current git/CI evidence. A current
commercial recommendation is sourced exclusively from the platform
decisions/backlog; when it contains no explicit commercial selection, the
recommendation is `none`.

It does not start a server, read a database, mutate a ledger, call
Hermes/OpenClaw, execute cleanup, call billing providers, enable hosted service
claims, introduce Postgres requirements, or merge PR #22.

## Verification

- `python3 scripts/commercial_handoff_status_smoke.py`
- `python3 scripts/commercial_current_evidence_status_smoke.py`
- `python3 scripts/commercial_evidence_packet_index_smoke.py`
- `python3 scripts/release_branch_control_smoke.py`
- `python3 -m py_compile scripts/commercial_handoff_status_smoke.py scripts/release_evidence_packet_smoke.py`
- `python3 scripts/secret_scan_smoke.py`
- `python3 scripts/release_evidence_packet_smoke.py`
- `git diff --check`

## Acceptance Checklist

- [x] Handoff evidence is generated from tracked historical docs and current
  git/CI readback without turning the docs into current backlog.
- [x] The packet reports a historical clean-room lane catalog without copying
  PR #22 or assigning current lane states.
- [x] The packet reports a historical component catalog and emits no current
  next generator.
- [x] Any current recommendation must come from
  `docs/templates/platform/DECISIONS_AND_BACKLOG_V1.md`; absent an explicit
  commercial selection, it is `none`.
- [x] The smoke fails when CI/release wiring is missing, unsafe commercial claims
  appear, token-like material appears, or packet docs embed a stale hard-coded
  SHA.
- [x] The command is wired into CI and the release evidence command manifest.

## Known Limitations

- This is a historical catalog/readback only. It cannot schedule promotion,
  receipt, migration, deployment, or other commercial work.
- Component regression smokes remain independently guarded, but their presence
  does not make them current priority or advance the platform release state.
