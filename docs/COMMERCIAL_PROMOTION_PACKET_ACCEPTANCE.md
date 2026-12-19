# Commercial Promotion Packet Acceptance

## Scope

This slice adds a read-only commercial promotion packet generator. It bundles
current source evidence references for promotion review: exact HEAD, current
CI state, promotion preflight, strict release evidence, the commercial packet
index, and the release command manifest.
The platform exact matrix and current defect ledger are authoritative; v1.5
`READY_TO_MERGE` fields are retained only as historical component inputs.

It is not a hosted, billing, cleanup, Postgres, or live-runtime readiness claim.

## Command

```bash
python3 scripts/commercial_promotion_packet_smoke.py
```

Strict local ready check:

```bash
python3 scripts/commercial_promotion_packet_smoke.py --require-ready
```

## Expected Behavior

- The default command passes when packet wiring and safety checks are valid.
- `promotion_packet_ready` mirrors the qualified
  `release_state.promotion_ready` value for a valid packet. The nested current
  authority deliberately omits generic `eligible` and `ready_to_merge` fields.
- Both declared checklist states being
  `READY_TO_MERGE`, zero unchecked checklist items, a clean working tree, an
  upstream with exact `ahead=0` and `behind=0`, and exact-head CI that is both
  completed and successful is necessary legacy evidence, not sufficient packet
  readiness.
- Packet readiness also requires a promotable exact-matrix state and no open
  current `CUR-*` defect-ledger row. The current authority is `NOT_RELEASED`,
  so the packet remains not ready even under an all-green legacy fixture.
- Missing upstream, ahead/behind drift, dirty state, declared-state mismatch,
  unchecked work, wrong-head CI, pending CI, and failed CI all keep
  `promotion_packet_ready=false`.
- Source-validation or safety failures also keep the alias false and fail the
  report in both modes.
- `--require-ready` fails until the same strict conditions are true.

## Evidence Shape

The schema-v2 commercial envelope includes a schema-v3 `release_state` object
plus `included_packets`
for current evidence status, release evidence, commercial handoff status, and
promotion preflight. Its fixed-order requirements and blockers preserve the
declared values and observed checklist, worktree, upstream, and CI facts. The
top-level blocker list additionally reports `source_validation_failed` when
packet wiring or safety is invalid.

It also emits `evidence_refs` that point reviewers to the source commands and
docs instead of copying rendered packet snapshots. A structurally valid packet
with unavailable or in-progress CI exits successfully by default while
`promotion_packet_ready=false`; only strict mode fails on effective
ineligibility.

The nested state separates `release_publish_authorized` from
`final_receipt_verified`. An explicit external governed attestation binds the
exact frozen commit, tag, matrix, defect ledger, release-evidence manifest,
artifact manifest, and canonical payload; repository-tracked candidates are
not inputs. The production CLI has no trusted verifier adapter today, so the
publish gate remains fail-closed. The Final Pack receipt is a distinct external
raw-digest- and frozen-manifest-bound, closed-schema post-release record, requires a separate
trusted readback, and cannot authorize the first draft creation.

## Safety Boundaries

- No server start.
- No DB read.
- No ledger mutation.
- No billing, cleanup, hosted, Postgres, Hermes, OpenClaw, or live runtime call.
- No `.env`, credentials, raw logs, raw prompts, raw responses, private
  transcripts, or PR #22 contents.
- The packet references current-source evidence commands and docs; it does not
  commit rendered packet snapshots as authority.

## Verification

```bash
python3 scripts/commercial_promotion_packet_smoke.py
python3 scripts/commercial_promotion_preflight_smoke.py
python3 scripts/commercial_handoff_status_smoke.py
python3 scripts/commercial_current_evidence_status_smoke.py
python3 scripts/commercial_evidence_packet_index_smoke.py
python3 scripts/current_release_authority_smoke.py
python3 scripts/release_branch_control_smoke.py
python3 -m py_compile scripts/commercial_promotion_packet_smoke.py scripts/release_effective_state.py scripts/current_release_authority.py scripts/release_evidence_packet_smoke.py
python3 scripts/release_evidence_packet_smoke.py
python3 scripts/secret_scan_smoke.py
git diff --check
```

## Known Limits

- This packet is still a review packet, not commercial product readiness.
- Manual live Hermes/OpenClaw product evidence remains separately confirmed and
  intentionally excluded from CI.

## Next Slice

Add `commercial_receipt_plan_smoke.py` to define the human receipt expected
before risky commercial changes.
