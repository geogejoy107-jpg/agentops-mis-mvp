# Historical Loop Work Packet Decision Acceptance

> Status: **HISTORICAL_PROJECT_EVIDENCE**.
> This file preserves the result of a point-in-time implementation slice. Its
> branch, recorded command results, release label, limitations, and proposed
> follow-up are not current instructions and cannot advance release state.
> Current candidate state: **NOT_RELEASED**. Current release truth:
> `docs/templates/platform/EXACT_RELEASE_ACCEPTANCE_MATRIX_V1.md`; current
> defects: `docs/templates/platform/DEFECT_LEDGER_V1.md`; current decisions and
> executable backlog: `docs/templates/platform/DECISIONS_AND_BACKLOG_V1.md`.

Date: 2026-07-01

Historical branch: `codex/osbi-loop-decision-mainline`

## Historical Slice

This slice recorded the smallest useful OSBI loop-decision layer that was
ported onto the then-current `origin/main`. It added a read-only
`agent_work_packet_decision_v1` projection for Hermes/OpenClaw/Codex local loop
callers so agents could consume the compact work packet without scraping the
full supervision payload.

## Historical Slice Boundary

- Added `GET /api/operator/loop-supervision?decision=1`.
- Added `agentops operator loop-supervision --decision`.
- Kept the server copy-only: no shell execution, no live Hermes/OpenClaw run,
  no approval decision, no ledger mutation, and no raw prompt/response/token
  persistence.
- Kept Research Lab consumption as an optional explicit contract only. Missing
  `research_lab_consumption` metadata on the then-current main did not force
  ordinary packets into `record_research_consumption_first`.
- Did not port the loop-driver decision consumer from the OSBI branch; the old
  record proposed that work as a later slice.

## Historical Verification

The commands and results below are retained only as evidence for that old
slice. They do not attest the current checkout or authorize execution of the
historical branch plan.

```bash
python3 -m py_compile server.py agentops_mis_cli/agentops.py
python3 scripts/operator_loop_supervision_smoke.py
python3 scripts/release_evidence_packet_smoke.py
python3 scripts/secret_scan_smoke.py
git diff --check
```

Historical recorded results:

- `py_compile`: pass
- `operator_loop_supervision_smoke`: pass, no failures, `secret_leaked=false`
- `release_evidence_packet_smoke`: then recorded pass with
  `release_status=READY_TO_MERGE`; this legacy label is superseded and does not
  override the current platform state **NOT_RELEASED**
- `secret_scan_smoke`: pass, 0 findings
- `git diff --check`: pass

## Historical Known Limitations

- The decision projection classified the next copyable command; it did not run
  the command.
- Loop-driver consumption of `agent_work_packet_decision_v1` was left as a
  separate v1.5 follow-up proposal, not current backlog.
- Real Hermes/OpenClaw runtime execution was intentionally out of scope for the
  historical read-only governance projection.

## Historical Proposed Next Slice — Not Executable

The following was the proposed follow-up at the time. It is retained as
provenance only and must not be scheduled or executed as current backlog. Any
new work must be selected from the current platform authorities listed above.

Historical proposal: port the loop-driver consumer from the OSBI branch after
that decision projection was merged:

- fetch decision gate in loop-driver preview and confirmed paths
- expose before/after/final decision readback
- extend `scripts/operator_loop_driver_smoke.py`
