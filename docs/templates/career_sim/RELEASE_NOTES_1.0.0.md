# Career Sim 1.0.0 Candidate release notes

> Status: **HISTORICAL_COMPONENT_CANDIDATE / NOT_RELEASED**. This file records
> the reviewed Career component candidate; it is not current production,
> completion, or release authority. Current authority is
> `docs/templates/platform/EXACT_RELEASE_ACCEPTANCE_MATRIX_V1.md` and current
> blockers are in `docs/templates/platform/DEFECT_LEDGER_V1.md`, including
> `CUR-C2-001`; current priority is
> `docs/templates/platform/DECISIONS_AND_BACKLOG_V1.md`.

First candidate includes the full Career domain contract; deterministic
48-month reference executor; explainable policy and seven-role team; persisted
restart/replay; state/action/receipt hashes; multiseed benchmark; independent
score and Unicode/multilayer-JSON future-isolation evaluators; transactional
step/shared-outbox delivery port and Core memory ports; per-month trusted official receipt
gates; durable exact-once timeout reconciliation; fully bound RuntimeReceipts;
cross-process migration/backup/restore ledger; API/CLI/UI projections; and
operator/security documentation.

Corrective candidate gates add concrete C0 public-key-only official composition
verification with a signed full executable-file manifest; registered governed
report and terminal-receipt-bound submission API/CLI/UI actions; atomic
migration SQL failure restoration; and a frozen staged-C0 SDK compatibility
hash. Candidate manifest provenance uses the all-zero unbuilt sentinel. A
governed packager must stamp the exact reviewed commit and recompute manifest
integrity in the release artifact; the tracked candidate never guesses a SHA.

C2-007 hardening removes boolean trust from authority grants, permission
decisions, PreparedAction readback, runtime receipts, official monthly and
terminal/export receipts, and lifecycle authorization/terminal receipts. The
production factories own C0's concrete revocable public-key verifier; tests
export exact hardened C0 object `fc7882adad2fae96309df70b7db66c7384abaa53` with
`git archive` instead of importing a mutable sibling worktree.

At this historical candidate boundary, corrective re-review hardening removed
the receipt-verifier parameter from the candidate service/workflow factories,
replaced mounted trust with a fresh C0
operator-configured verifier per verification without retaining it on the
service, rejects post-factory/post-mount instance mutation and same-path
lookalikes, and moves MemoryReview readback to the purpose-separated
`payload + proof + receipt_hash` C0 Ed25519 contract with complete authority
bindings.

This historical component candidate was `Canonical=false` and was never
released. Its former blocker summary is superseded: current Career/shared
write authority still has the internal P0 prerequisites recorded in
`CUR-C2-001`, in addition to the official simulator and governed shared-runtime
acceptance gates. Consequently `CAREER_LINE_COMPLETE=false`, and the overall
project remains `NOT_RELEASED` rather than `BLOCKED_EXTERNALLY`.

The profile identity correction reserves `bdci_2026_career` exclusively for
the unavailable official path and gives the deterministic offline simulator
the distinct `career_reference_v1` identity across API, fixtures, UI creation,
benchmarks and tests. Official resolution can no longer silently select the
reference executor.
