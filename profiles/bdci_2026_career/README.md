# BDCI 2026 Career Profile v1

The profile fixes a 48-month horizon, deterministic seed, month-24 restart,
model-call/cost budgets, future-information policy, policy/evaluator versions,
multiseed minimum and a machine submission envelope.

The profile selects `simulator_mode=official` and deliberately pins
`simulator_version=NOT_AVAILABLE` until C0 supplies and authorizes an exact
official distribution/version. It never falls back to the reference simulator.
The official composition must come from C0's concrete revocable public-key
verifier and exact signed distribution-file manifest; this profile alone cannot
select or authenticate executable code.
Offline tests use a separate `reference_profile()` fixture whose evidence kind
is `offline_reference_only`; those tests cannot supply an official score or
final competition submission.
