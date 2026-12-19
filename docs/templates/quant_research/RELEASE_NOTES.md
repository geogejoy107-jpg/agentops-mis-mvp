# Quant Research Template 1.0.0 Candidate

Current candidate state: **NOT_RELEASED**; `canonical=false`.

Implemented internally: versioned manifest/profile; 18 Quant domain models;
truthful provider abstraction; immutable snapshot/cutoff/lineage/cache; data
quality; research/signal/ranking; portfolio and risk policy; deterministic
cost/slippage backtest; point-in-time/no-lookahead/OOS guards; trades/metrics;
100% evidence-bound claims/report; QuantReceipt; hashed restart checkpoints;
migration/backup/rollback with restart-safe bindings; injected MIS Core
transactional outbox with no template-owned worker/state; shared runtime/evidence
readback ports; callable API handlers and a domain CLI-to-API dispatcher; UI declarations;
security/operations docs and reference E2E.

A prior corrective slice implemented fixes for earlier findings covering
decision-date selection, Risk Officer rejection, cryptographic official
receipts, project scope, business/outbox atomicity, lifecycle authorization,
restore ledger durability, complete runtime restart bindings, pre-side-effect
budgets, explicit cache/refresh, and nine-role parameter consumption. This
lineage description is not a current independent-review PASS.

The subsequent strict-review remediation replaces static historical portfolio
replay with a Risk Officer-bound allocation schedule for every decision date.
Each schedule is recomputed and checked from data available before the next
trade, and the backtester executes the exact approved symbols and asymmetric
weights. Immutable repository reads now rehash stored JSON and reconstructed
snapshots rehash their full market-data body. Migration apply/restore/rollback
methods are bound to their exact approved operation and inputs. Restore uses a
hash-bound, fsync-persisted recovery journal outside the overwritten database;
fault injection after database overwrite proves that a restarted adapter
restores both the domain database and its migration ledger without consuming a
second approval.

The proposal approval chain now hashes the complete execution semantics,
including scope, snapshot, positions, cash, turnover, risk budget, policy and
every decision-date allocation. A Core proposal Artifact and risk Evaluation,
durable RiskDecision, checkpoint, protocol, computation, backtest Artifact,
report, audit and QuantReceipt all carry the same proposal hash. Restart reads
the approved proposal and decision from durable storage and revalidates Core
evidence; approval-after-substitution and same-ID body rewrites fail closed.

The restart hardening follow-up freezes the initially consumed Core authority
tuple and action hash, introduces a full canonical `risk_decision_hash` with a
deterministic decision ID, and propagates it through every downstream evidence
surface. Recovery also replays the original fixed proposal Artifact and risk
Evaluation idempotency keys and requires Core to return their first immutable
IDs. Regression tests reject replacement Approval/PreparedAction, synchronized
Evaluation/local-record/checkpoint rebinding, and arbitrary RiskDecision ID
forks. A separate exact-mount gate runs the Quant allowlist through C0's real
`TemplateEntrypointRegistry`/`TemplateSDK`; shared router/AppShell deployment
is not proven by that internal compatibility test.

The C0 mount proof is reproducible at frozen dependency commit
`fc7882adad2fae96309df70b7db66c7384abaa53`. The gate requires that exact C0
HEAD and a clean index, exports the commit with `git archive`, and places only
that exported tree ahead of the Quant repository on `PYTHONPATH`. A negative
run exports historical contract base `1bce8f9e0312df9a29635a6988b62cd297b1ab14`
and proves it cannot supply `template_runtime.sdk`. No SDK import is taken from
the mutable sibling working tree.

The exact shared mounting work is recorded in `CHANGE_REQUEST_C0_MOUNT.md`.

The authority-boundary candidate was designed to remove acceptance of
truth-shaped Core mappings. It depends on C0's exact
`TrustedCoreReceiptVerifier` for
purpose-separated Ed25519 receipts across governance, official-data acceptance,
runtime, evidence, memory, outbox, API and lifecycle/migration paths. Quant asks
the C0 production factory for a fresh operator-configured public-key
verifier only after each external callback returns. The official provider contributes source evidence but
cannot inject a second RSA or template-owned authority; MIS acceptance uses
`quant.core.official_data.receipt` with complete source and revocation bindings.
Tests run against an immutable `git archive` export of
C0 commit `fc7882adad2fae96309df70b7db66c7384abaa53`, exercise the real Ed25519
positive chain and reject structural, caller-owned RSA, signature, payload,
purpose and binding forgeries.

The follow-up production-construction candidate removes verifier injection from
the ordinary `QuantResearchService` and `SnapshotBuilder.build` APIs. Its
production path retains no verifier across a Core callback: each receipt gets a fresh exact
zero-field C0 verifier after the callback. C0's sealed verifier owns operator
configuration, descriptor-bound store identity and implementation checks. The
production test constructor and snapshot verifier hooks were removed. Regression
tests reject arbitrary paths, private-state mutation, same-path store replacement,
class-level verification monkeypatches, unsigned envelopes and direct-constructor
verifier arguments, including mutations performed inside governance callbacks.

The handoff does not claim a self-referential embedded fix SHA. Its
`fix_commit` remains null and the delivery packet must externally stamp an exact
40-hex SHA equal to `git rev-parse HEAD`.

## Open internal gates

Shared product-mount gate classification: `INTERNAL`.

- P1: exact candidate `1af116dc...` was rejected because its external verifier
  was weaker than its builder and malformed nested JSON leaked Python
  exceptions. Execute plan `plan_198ba4586b02bdbe`, then rerun exact tests and
  independent review; the implementation-lineage descriptions above do not
  override that rejection;
- P0: the shared POST mutation path remains fail-closed until one canonical
  domain-intent hash is bound to C0 resume authority with compatible identifiers
  and domain-specific least-privilege permissions;
- the shared CLI has no mounted `agentops template quant-research` subcommand;
  the manifest command grammar remains a domain declaration and this ordinary
  internal integration gate must close after the shared POST prerequisites;
- the exact C0 registry/SDK mount, cross-template isolation and callable
  registration tests are internal evidence only and do not close either shared
  product mount.

## External acceptance gates

Official-resource and governed-release gate classification:
`EXTERNAL_AFTER_INTERNAL_CLOSURE`.

- approved official BDCI/target stock pool and market data;
- governed official provider receipt and real snapshot;
- real backtest on that exact snapshot plus independent reviewer receipt;
- shared openJiuwen/JiuwenSwarm real team run;
- authorized protected PR, release, deployment and exact readback only after all
  internal P0/P1/P2 findings and exact gates close.

Therefore `QUANT_LINE_COMPLETE=false`. The committed fixture cannot satisfy
any real-data claim, and the candidate remains **NOT_RELEASED** with
`canonical=false`.
