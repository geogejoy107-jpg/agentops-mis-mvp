# Final Pack Closure Preflight Acceptance

Status: advisory preflight / no release authority

`scripts/final_pack_closure_state.py` is a separate Final Production
4-Conversation Pack closure gate above ordinary merge readiness. It does not
change `scripts/release_effective_state.py`, its schema v2, or its fixed eight
merge-readiness requirements. Effective `READY_TO_MERGE` is necessary release
engineering evidence; it is not sufficient for Final Pack `COMPLETE`.

The ordinary release path now also uses
`scripts/current_release_authority.py`. That binder preserves the v1.5 packet
as historical input and keeps the current platform `NOT_RELEASED` decision
authoritative.

## Safe command boundary

CI and ordinary local verification run only the non-strict command:

```bash
python3 scripts/final_pack_closure_state_smoke.py
```

The command uses conservative unverified current observations, exits zero when
the contract and adversarial fixtures pass, and reports:

```text
candidate_state=NOT_RELEASED
final_state=null
receipt_issuance_eligible=false
complete_eligible=false
```

It does not read tracked declarations as promotion authority, issue or write a
receipt, mutate MIS, call a provider, contact GitHub, deploy, change canonical
state, or execute a live runtime.

The strict command is an intentional negative authority sentinel and must fail
against the conservative defaults:

```bash
python3 scripts/final_pack_closure_state_smoke.py --require-final-state COMPLETE
```

## Fixed requirement groups

The pure helper receives already-observed facts. Missing, extra, mistyped, or
non-canonical observations fail closed. Requirement groups and keys have fixed
wire order.

### Internal

```text
internal_observation_shape_valid
platform_complete
research_implementation_complete
career_implementation_complete
quant_implementation_complete
migrations_and_rollback_pass
security_review_pass
concurrency_and_recovery_pass
no_production_placeholders
docs_and_operations_complete
mis_dogfood_ledger_verified
defect_counts_shape_valid
defect_counts_type_valid
no_open_p0_p1_p2_defects
p3_disposition_shape_valid
p3_documented_and_explicitly_accepted
commit_observation_shape_valid
integration_commit_valid
integration_test_commit_matches_integration
```

Boolean observations must be exact booleans. P0, P1 and P2 must each be the
exact integer zero; every defect count must be an exact nonnegative integer no
greater than 2,147,483,647. Values outside that bounded JSON-safe domain fail
closed and are rendered as null in the observed output.
When P3 is nonzero, `documented` and `explicitly_accepted` must both be exact
`true`; a zero P3 count does not manufacture an acceptance decision.
Integration and integration-test identities must be lowercase 40-hex commits
and match exactly. These are the internal, pre-merge evidence required before
an external-resource blocker can qualify.

### External

```text
external_observation_shape_valid
external_observation_types_valid
research_line_complete
career_line_complete
quant_line_complete
real_integration_tests_pass
final_pr_mergeable
deployment_readback_verified
main_commit_valid
lineage_observation_shape_valid
lineage_observation_type_valid
integration_to_main_lineage_readback_verified
main_test_commit_matches_main
deployment_commit_matches_main
external_stage_consistency_valid
```

The external domain and integration flags require exact booleans. Main,
main-test, and deployment identities must be lowercase 40-hex commits; the
main test and deployment must bind the exact main release commit. Integration
and main may differ for a merge, squash, or rebase, so lineage is a separate
bounded reference claim with exact `source`, `relation`, `reference_id`,
lowercase 64-hex `verification_hash`, and `verified=true`. Source/relation pairs
are closed to local Git or GitHub readback. A `same_commit` claim requires equal
SHAs; every other supported relation requires distinct SHAs.

`external_stage_consistency_valid` enforces release chronology. An incomplete
domain keeps aggregate real integration, PR, main, lineage, main test and
deployment evidence pending; a missing main keeps lineage, main test and
deployment pending; and a missing lineage or main test keeps deployment
pending. Pending commits use `null`, pending flags use exact `false`, and
pending lineage uses the exact null-valued reference shape with
`verified=false`. Malformed or contradictory downstream evidence is a
non-coverable veto, not an external blocker.

### Receipt

```text
receipt_observation_shape_valid
receipt_stage_consistency_valid
final_release_receipt_verified
receipt_commit_matches_main
```

Receipt verification is an input claim that must be an exact boolean. The
receipt commit must be lowercase 40-hex and equal to the main release commit.
The only valid pre-issuance representation is the exact observation shape with
`verified=false` and a null receipt commit. A verified receipt is stage-valid
only after every internal and external requirement is true and its commit
matches main. Malformed, mistyped, populated-but-unverified, or premature
receipt evidence fails closed.
The Final Pack's distinct `integration_commit` and `main_commit` identities are
therefore preserved instead of assuming a fast-forward release. Because a
pure helper cannot authenticate either claim, satisfying this group computes
eligibility only and never establishes an attained final state.

## Two-stage closure

`receipt_issuance_eligible` requires every internal and external requirement,
but deliberately does not require a receipt that has not yet been issued.
`complete_eligible` additionally requires a receipt-readback claim and the
exact receipt commit. A caller declaration cannot skip either stage. Regardless
of caller-supplied observations, the pure helper always keeps `final_state`
null, `candidate_state=NOT_RELEASED`, and
`authority.attained=false`. It reports only `preflight_target_eligible` and the
per-target eligibility results. A separate governed component must authenticate
the references, execute any authorized write, read it back, and own the final
state transition.

The helper is advisory even when its pure fixture is all green. Receipt issue,
external writes, canonical promotion, and final declaration remain governed
actions with independent readback.

## Pre-release authorization is not the Final Pack receipt

The pre-release governed authorization and the post-release Final Pack receipt
must not be collapsed. Only an explicit external governed attestation may bind
the frozen commit, tag, matrix, defect ledger, release-evidence manifest,
artifact manifest, publish action, canonical payload, approval, and independent
verification identities. Repository-tracked candidates are ignored.
`release_publish_authorized` also requires a trusted external verifier readback
before `gh release create`; the protected Environment alone is only a human
permission boundary.

The Final Pack receipt is generated only after release/install/deployment and
readback. It is an external record whose raw digest, frozen evidence/artifact
manifest hashes, and complete closed schema are checked before a separate external verifier succeeds; a tracked template
or pointer is never authority. Only then may `final_receipt_verified` support
canonical promotion and `COMPLETE`, and only if the pre-release publish
authorization was also satisfied. Requiring that final receipt before the
first publish action would create an invalid chronology, while allowing it to
retroactively replace a missing publish authorization would erase governance;
the gate permits neither shortcut.

## `BLOCKED_EXTERNALLY`

`BLOCKED_EXTERNALLY` is eligible only when:

- every internal requirement, including exact-zero P0/P1/P2, is true;
- P3 is zero or is both documented and explicitly accepted;
- at least one coverable external requirement is open;
- exactly one blocker is present;
- its identifier, description, and recovery action are bounded, nonblank, and
  free of token-like material or control characters;
- `code_resolvable` is the exact boolean `false`; and
- its category is one of the closed Final Pack resource/permission classes;
- its ordered coverage contains exact-string keys and equals all and only the
  currently open external keys,
  stays inside that category's allowlist, and includes the category-specific
  root cause rather than only downstream PR/deployment keys; and
- its evidence reference has a category-compatible source, bounded reference
  ID, lowercase 64-hex verification hash, and exact `verified=true` claim.

Closed categories are provider credential, GPU capacity, official Career
simulator, official Quant data, repository permission, and deployment
permission. For example, GPU capacity must cover `research_line_complete`, not
merely relabel `final_pr_mergeable` or deployment readback as external. Generic
test failure, code failure, merge conflict, and arbitrary infrastructure labels
are not external categories.

Resource and data blockers are pre-merge: their open-key coverage includes the
required downstream real-integration, PR, main, lineage, main-test and
deployment gates. Repository permission may root at PR, missing main, missing
lineage evidence, or a canonically pending main test. Deployment permission
may qualify only after the
preceding main/lineage/main-test gates are satisfied. This prevents a fixture
from claiming post-merge/deployment evidence while simultaneously declaring an
earlier resource gate blocked.

Canonical pending receipt state is not an external blocker and is not included
in this target's blocking reasons. Malformed or mistyped receipt observations,
a populated or verified receipt before the internal/external release stage,
an internal defect, multiple blockers, partial/extra coverage, or a
code-resolvable issue keeps
`blocked_externally_eligible=false`. Even a valid classification is advisory:
the evidence reference is not authenticated by the pure helper and
`final_state` remains null.

## `FAILED`

`FAILED` eligibility is never inferred from missing evidence or a failed test.
It requires a bounded decision evidence-reference claim with a closed source,
reference ID, lowercase 64-hex verification hash and exact `verified=true`, plus
a bounded, nonblank, safe reason. The helper neither authenticates nor persists
that decision and still leaves `final_state` null.

## Acceptance matrix

Python 3.11 and 3.14 must both prove:

- each fixed requirement fails independently and appears in fixed blocker
  order;
- a literal oracle binds all 14 authoritative Final Pack condition names and
  their fixed groups independently of the production constants;
- integer/string boolean deception and boolean defect counts fail closed;
- P3 accepts only an exact bounded nonnegative count, rejects oversized values
  without leaking them into JSON output, and requires exact documented plus
  explicitly-accepted disposition when nonzero;
- uppercase, short, malformed, and mismatched commit identities fail closed;
- integration tests bind integration; main tests, deployment and receipt bind
  main; and lineage source/relation/reference/type deception fails closed;
- pre-merge resource blockers cannot coexist with downstream main, lineage,
  main-test, deployment or premature/malformed receipt claims;
- receipt issuance can become eligible before `COMPLETE`, but `COMPLETE`
  requires verified exact-commit receipt readback;
- valid, absent, multiple, blank, overlong, canonical token/key-like,
  C0/C1-control-bearing, code-resolvable,
  unknown-category, rootless relabel, evidence-reference, and partial-coverage
  external blocker variants behave fail closed;
- `FAILED` requires the explicit verified-decision contract;
- conservative current defaults return zero with `NOT_RELEASED`, while strict
  `COMPLETE` returns nonzero; and
- output is deterministic, JSON-safe, token-omitting, and side-effect free.

The clean-machine gate runs the same non-strict smoke from a detached exact
checkout. CI must never run the strict final-state command. That strict command
is a negative authority guard: it must remain nonzero because this pure
preflight never owns an authenticated final-state transition. Authoritative
finalization requires a separate governed adapter that authenticates references,
performs any authorized receipt write, reads it back, and records the transition.
