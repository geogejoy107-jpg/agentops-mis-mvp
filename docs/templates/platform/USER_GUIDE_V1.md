# Template Platform User Guide v1

Use the Template Catalog to inspect validated packages and compatibility, Install Preview to review the exact version/action hash, Installed Templates for workspace state, Template Detail for declared capabilities, Versions and Upgrades for migration readiness, Permissions and Tools for allow/ask/deny behavior, Product Profiles for scenario configuration, and Health and Diagnostics for registry/runtime/queue status.

The UI explicitly represents loading, empty, degraded, error, recovery and permission-denied states. A green registry does not mean an external runtime, simulator, official dataset or GPU is ready. An unavailable external gate remains unavailable; the product must not replace it with fixture success.

Privileged actions follow preview → Approval → execute-once → readback → receipt. If an action waits for approval, review its exact target and action hash in MIS. If execution times out, refresh/read back instead of clicking twice. Never paste credentials or raw private prompts into a template manifest, profile or diagnostic report.
