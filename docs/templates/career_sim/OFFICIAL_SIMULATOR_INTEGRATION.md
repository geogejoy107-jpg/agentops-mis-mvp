# Official simulator integration gate

Current state: `NOT_AVAILABLE`.

No official/target Career simulator distribution, protocol, exact version or
competition fixture was found or supplied. The product therefore does not make
an official 48-month, official score or submission-readiness claim.

To close the gate, an authorized owner must provide:

1. the official distribution/source and license;
2. exact version and integrity pin;
3. a bridge implementing initialize/observe/legal_actions/step/score/snapshot/
   restore/terminate;
4. a future-isolation receipt on every observation;
5. deterministic seed and official input/output/submission contract;
6. authorized full 48-month run, restart at or before month 24, persistent
   restore, replay hash, at least three unique seeds and independent score;
7. a MIS-linked official receipt and report.

C0 must turn those inputs into a purpose-scoped Ed25519 composition receipt
verified by the concrete public-key-only verifier returned by its
`build_core_receipt_verifier` operator composition boundary. The
signed payload includes the exact distribution/version/module, bridge contract,
entry digest, complete executable-file manifest and aggregate hash. A profile,
an arbitrary factory, a fake verifier or bridge-owned `signature_verified`
boolean cannot create an official composition.

The same sealed composition verifies every official monthly receipt and the
fresh terminal receipt used by report promotion and export. Monthly payloads
bind both the Career domain receipt ID and distinct official receipt ID; the
terminal payload binds the full 48-month chain hashes and final state.

`OfficialCareerSimulatorAdapter` enforces exact version, required methods,
bounded timeout/retry and future-isolation proof. It never silently selects the
reference simulator.
