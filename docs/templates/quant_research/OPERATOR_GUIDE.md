# Quant Research operator guide

## Configure

1. Install through Template Platform preview → Approval → execute/readback/receipt.
2. Configure an approved provider using an opaque secret reference. Never put a
   token in a URL, profile, environment example or receipt.
3. For official mode, bind the governed integration receipt and license. MIS
   Core must return a `quant.core.official_data.receipt` envelope signed by the
   same C0 trust root; a provider or caller-owned trust store is insufficient.
4. Load the point-in-time stock pool, trading calendar, cutoff and refresh policy.
5. Review portfolio/risk limits, budgets, costs and out-of-sample window.
6. Set `AGENTOPS_CORE_RECEIPT_TRUST_STORE` to an absolute operator-owned C0
   public-key store. The file must not be a symlink or group/world writable and
   its Ed25519 keys must explicitly allow the Quant receipt purposes documented
   in `SECURITY.md`. No private key belongs in the application configuration.
7. For the shared server read bridge, set
   `AGENTOPS_CORE_RECEIPT_SIGNING_KEY` to the absolute service-owned private-key
   file and `AGENTOPS_CORE_RECEIPT_SIGNING_KEY_ID` to its matching trust-store
   key. The key entry must allow `quant.core.permission.read`; missing or
   mismatched configuration returns a typed 503 and never an unsigned result.
8. Open a Quant solution with an explicit registered Core project, for example
   `?project_id=project:quant`. Add `run_id` only for actions. The UI does not
   invent either reference, and the server rejects duplicate or unknown fields.

The current integrated shared-server slice exposes signed read models and
degraded runtime health only. POST routes remain unavailable until Core
PreparedAction/Approval and execution adapters are integrated.

## Run

Start from a verified MIS Plan and Run. The workflow freezes a snapshot before
research. Inspect the Data Quality Evaluation, then thesis/signal/candidates,
PortfolioProposal and mandatory Risk Officer Evaluation. Only a passing risk
decision can start backtest review. Review trades, costs, metrics, claims,
report and final QuantReceipt.

If interrupted, use `resume` with the same workflow/Core IDs. A checkpoint hash
mismatch is tampering and must be reconciled, not overwritten. A stale snapshot
requires explicit refresh and a new snapshot ID; history is retained.

## Reference mode

The committed CSV is synthetic. It validates the internal path but the receipt
must say `source_mode=reference_fixture`, `official_data_integration_pass=false`,
`real_backtest_pass=false`, and, unless run, `runtime_integration_pass=false`.

## Failure response

- `runtime unavailable`: repair the shared C0 openJiuwen runtime; do not mock success.
- `duplicate/missing/future row`: quarantine import and correct upstream data.
- `risk rejected`: revise proposal/limits through review; never bypass Risk Officer.
- `checkpoint hash mismatch`: restore verified backup or reconcile with Core audit.
- `report mismatch`: block delivery until all metrics/claims/artifacts agree.
- `official receipt absent`: remain external-blocked; never promote fixture evidence.
- `Core receipt signature/purpose/revocation failed`: stop before retrying;
  reconcile the C0 issuer, purpose allowlist and operator trust store.

Uninstall archives historical records. A non-empty schema is never dropped by
the domain rollback command.
