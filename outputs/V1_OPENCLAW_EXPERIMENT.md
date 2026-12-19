# V1 OpenClaw Experiment

> Status: **HISTORICAL_EXPERIMENT_EVIDENCE**.
> This receipt is scoped only to the named historical task, run, and
> evaluation. It is not current, governed, or release evidence. Current release
> truth: `docs/templates/platform/EXACT_RELEASE_ACCEPTANCE_MATRIX_V1.md`.
> Current defects: `docs/templates/platform/DEFECT_LEDGER_V1.md`. Current
> decisions: `docs/templates/platform/DECISIONS_AND_BACKLOG_V1.md`.

- Status: PASS
- MIS task: `tsk_v1_openclaw_observability`
- MIS run: `run_v1_openclaw_probe_20260613T122349Z`
- Evaluation: `eval_620122bb55c9`
- Memory candidate: `mem_5900aa71672e`

## OpenClaw Probe

- OK: `True`
- Provider/model: `agnes` / `agnes-2.0-flash`
- Duration ms: `2160`
- Tokens: input `19207`, output `7`, total `19214`
- Trace/run id: `efe68091-2287-4f22-83c0-fcd0526d9423`

## Safe Snapshot

- OpenClaw default model: `agnes/agnes-2.0-flash`
- Thinking default: `medium`
- Max concurrent: `4`
- Subagent max concurrent: `8`
- Sandbox mode: `off`
- Enabled cron jobs: `6` of `27`
- Subagent run index count: `0`

## Privacy Boundary

- Read safe metadata only: OpenClaw config defaults, cron job names/status counts, subagent run index counts.
- Did not read credentials, channel message bodies, or session transcript contents.
