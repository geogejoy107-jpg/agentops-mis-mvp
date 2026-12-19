# Commercial Promotion Preflight Acceptance

## Scope

This slice adds a read-only commercial promotion preflight packet. It tells an
operator whether the current branch can be promoted to review from current
tracked evidence, exact-head CI, branch sync, and clean working-tree state.
Current authority comes from the platform exact matrix and current defect
ledger; the legacy v1.5 checklist fields remain historical component inputs.

It is not a commercial readiness claim and does not execute hosted, billing,
cleanup, Postgres, Hermes, OpenClaw, or live-runtime work.

## Command

```bash
python3 scripts/commercial_promotion_preflight_smoke.py
```

Strict local promotion check:

```bash
python3 scripts/commercial_promotion_preflight_smoke.py --require-promotable
```

## Expected Behavior

- The default command passes when wiring and safety checks are valid.
- `promotion_ready` mirrors the qualified
  `release_state.promotion_ready` value for a structurally valid packet. The
  current-authority object intentionally exposes no generic `eligible` or
  `ready_to_merge` verdict.
- Both declared checklist states being
  `READY_TO_MERGE`, zero unchecked checklist items, a clean working tree, an
  upstream with exact `ahead=0` and `behind=0`, and exact-head CI that is both
  completed and successful is necessary legacy evidence, not current
  promotion authority.
- Current promotion additionally requires a single promotable state marker in
  `EXACT_RELEASE_ACCEPTANCE_MATRIX_V1.md`, a structurally valid current table
  in `DEFECT_LEDGER_V1.md`, and zero open `CUR-*` defects. The current
  `NOT_RELEASED` marker and current blocker rows therefore keep
  `promotion_ready=false` even if every legacy v1.5 input is green.
- Missing upstream, ahead/behind drift, dirty state, declared-state mismatch,
  unchecked work, wrong-head CI, pending CI, and failed CI all keep
  `promotion_ready=false`.
- Source-validation or safety failures also keep the alias false and fail the
  report in both modes.
- `--require-promotable` fails until the same strict conditions are true.

## Evidence Shape

The packet keeps its schema-v2 commercial envelope and carries a schema-v3
`release_state` object. `legacy_release_state` preserves the old pure-helper
packet unchanged. The current object adds matrix and defect-ledger hashes,
current defect IDs, `promotion_ready`, `release_publish_authorized`, and
`final_receipt_verified`. Only an explicit external governed attestation may
bind the exact frozen commit, tag, matrix, defect ledger, release-evidence
manifest, artifact manifest, canonical payload, and independent identities.
Tracked candidates are ignored. A separately wired trusted verifier is still
required for `release_publish_authorized=true`. The post-release Final Pack is
a separate external raw-digest- and frozen-manifest-bound, closed-schema record and requires its own
trusted verifier before canonical promotion/`COMPLETE` closure.

A structurally valid packet with unavailable or in-progress CI remains useful
review input: default mode exits successfully while `promotion_ready=false`.
Only strict mode turns effective ineligibility into a command failure.

## Safety Boundaries

- No server start.
- No DB read.
- No ledger mutation.
- No billing, cleanup, hosted, Postgres, Hermes, OpenClaw, or live runtime call.
- No `.env`, credentials, raw logs, raw prompts, raw responses, private
  transcripts, or PR #22 contents.
- Current PR #22 facts remain reference-only through the clean-room breakdown;
  the old branch is not copied or merged.

## Verification

```bash
python3 scripts/commercial_promotion_preflight_smoke.py
python3 scripts/commercial_handoff_status_smoke.py
python3 scripts/commercial_current_evidence_status_smoke.py
python3 scripts/commercial_evidence_packet_index_smoke.py
python3 scripts/current_release_authority_smoke.py
python3 scripts/release_branch_control_smoke.py
python3 -m py_compile scripts/commercial_promotion_preflight_smoke.py scripts/release_effective_state.py scripts/current_release_authority.py scripts/release_evidence_packet_smoke.py
python3 scripts/release_evidence_packet_smoke.py
python3 scripts/secret_scan_smoke.py
git diff --check
```

## Known Limits

- This is a promotion preflight only; it does not generate the final promotion
  packet.
- CI may legitimately be unavailable or in progress during branch development;
  that keeps `promotion_ready=false` without making the smoke fail by default.
- The production CLI has no trusted MIS/OIDC/fixed-trust-root verifier adapter.
  Missing external records or a self-claimed readback therefore keeps
  `release_publish_authorized=false`; a later Final Pack receipt cannot replace
  that pre-release authorization.
- Manual live Hermes/OpenClaw product evidence remains a separate explicitly
  confirmed gate.

## Next Slice

Add `commercial_promotion_packet_smoke.py` after this preflight is merged and
exact-head CI is green.
