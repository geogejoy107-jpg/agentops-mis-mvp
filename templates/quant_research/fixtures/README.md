# Reference fixture boundary

`reference_market_bars.csv` is synthetic deterministic data used only for
offline contract, leakage, recovery and evidence tests. Provider receipts label
it `source_mode=reference_fixture`; generated Quant Receipts must therefore set
`official_data_integration_pass=false` and `real_backtest_pass=false`.

It must never be renamed, copied, or promoted as official/BDCI evidence.
