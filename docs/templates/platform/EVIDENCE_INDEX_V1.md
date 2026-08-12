# Template Platform v1 Evidence Index

This index lists reproducible evidence families; it is not a final receipt.

| Evidence | Command or artifact | Current meaning |
|---|---|---|
| Python contracts | `python3.11/3 -m unittest discover -s tests/template_runtime` | Local shared contract/negative/restart/security coverage |
| Full schema | isolated environment with `jsonschema` | No optional schema skip |
| UI supply chain | `npm ci && npm run build && npm audit` | Exact lock build and advisory check |
| Governed lifecycle browser | Local same-origin production build + Playwright CLI | Candidate label visible; real preview/action hash/PreparedAction rendered; forged Approval rejected 403; 390px viewport has no horizontal overflow |
| HTTP scope and headers | `python3 scripts/template_platform_http_smoke.py` | Reader/write separation, typed validation and security headers |
| HTTP auth/security | `scripts/template_platform_http_smoke.py` | Template scopes, typed validation, security headers |
| Core security | existing bounded JSON, auth, scope, migration, audit and secret smoke scripts | Regression evidence against existing Core |
| Browser | Playwright desktop/mobile screenshots, console and request logs | Shared AppShell layout and API state evidence |
| Migration | `test_migration_adapter.py` and forced-failure service tests | Restart-safe readback/receipt and single-use restore |
| Outbox | `test_outbox_adapter.py` | Same-transaction rollback, claim/ack/DLQ/replay |
| SBOM | `scripts/generate_template_sbom.py` and `test_sbom.py` | Deterministic lock-bound component inventory |
| openJiuwen resolution | `generate_openjiuwen_resolution_candidate.py` and lock-matrix JSON | Six 148-artifact URL/SHA-256 closures: CPython 3.11-3.13 on Darwin arm64 and Linux x86_64/glibc 2.28+; 3.14 explicitly rejected by upstream metadata |
| openJiuwen isolated install | `verify_openjiuwen_resolution_lock.py --target ...` | Darwin arm64 CPython 3.11, 3.12 and 3.13 each installed all 148 exact URL/hash artifacts and imported/read back `openjiuwen==0.1.16`; Linux readback remains a Linux CI gate |
| openJiuwen local runtime | `OPENJIUWEN_LOCAL_RUNTIME_SMOKE_RECEIPT.yaml` | Exact wheel/provenance verification, isolated install/import and upstream three-agent TeamRuntime P2P smoke; no model/provider or MIS receipt |
| Threat/security | `SECURITY_REVIEW_V1.md`, `template-platform-threat-model.md` | Current AppSec assumptions and residual risks |

At RC time record exact Git SHAs, command outputs, hashes, timestamps and independent reviewer identities in MIS without raw secrets/prompts/responses.
