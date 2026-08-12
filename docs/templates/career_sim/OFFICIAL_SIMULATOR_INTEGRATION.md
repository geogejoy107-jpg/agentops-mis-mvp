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

`OfficialCareerSimulatorAdapter` enforces exact version, required methods,
bounded timeout/retry and future-isolation proof. It never silently selects the
reference simulator.
