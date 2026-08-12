# Career Sim 1.0.0 Candidate release notes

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
export exact C0 object `aa667fcc012a5eed4a6e823741d8867f750417a1` with
`git archive` instead of importing a mutable sibling worktree.

Corrective re-review hardening also removes the receipt-verifier parameter from
production service/workflow factories, replaces mounted trust with a fresh C0
operator-configured verifier per verification without retaining it on the
service, rejects post-factory/post-mount instance mutation and same-path
lookalikes, and moves MemoryReview readback to the purpose-separated
`payload + proof + receipt_hash` C0 Ed25519 contract with complete authority
bindings.

This is `Canonical=false` and not released. Official Career simulator and
shared openJiuwen execution remain external/shared blockers. Consequently
`CAREER_LINE_COMPLETE=false`.
