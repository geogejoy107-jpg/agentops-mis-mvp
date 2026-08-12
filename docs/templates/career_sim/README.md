# Career Sim Template v1 Candidate

Career Sim is a persistent, recoverable and replayable 48-month decision
simulation template for AgentOps MIS. It owns Career domain records only. MIS
Core remains authoritative for Workspace, Task, Plan, Run, Approval, Artifact,
Evaluation, Memory Review, Audit and Evidence.

## Current evidence status

| Surface | Status | Evidence meaning |
|---|---|---|
| Template manifest/profile | Implemented | Frozen v1 semantic validators pass |
| Offline/reference simulator | Implemented | Deterministic 48-month, restart, replay and multiseed tests pass |
| SQLite persistence/migration | Implemented | Domain-only WAL state, complete migration port, backup/restore and readback pass |
| UI/API/CLI SDK registrations | Implemented | Typed handlers and 20 route/state descriptors load through entrypoints |
| Official/target Career simulator | `NOT_AVAILABLE` | No distribution, exact version or protocol was supplied |
| Shared openJiuwen execution | External/shared blocker | Runtime dependency is not installed on the frozen base |

The offline/reference simulator is deliberately labeled
`offline_reference_only`. It is useful for local development, recovery,
benchmarking and a deterministic evaluator oracle, but it is not official BDCI
acceptance and cannot set `CAREER_LINE_COMPLETE=true`.

## Quick local verification

```bash
python3.11 -m unittest discover -v -s tests/templates/career_sim
python3.14 -m unittest discover -v -s tests/templates/career_sim
```

The profile is at `profiles/bdci_2026_career/profile.json`. The package manifest
is at `templates/career_sim/manifest.json`.

## Product boundaries

- Do not use this template for real hiring, firing or promotion decisions.
- Do not ingest real employee sensitive records.
- Simulation outcomes are not forecasts of a person's real life.
- A reference score is not an official competition score.
