# Template Platform v1 Current State and Handoff

Status: `IN_PROGRESS`, `canonical=false`.

Implemented on `feature/platform-runtime-v1`: platform schemas/services, frozen concrete Registry/Lifecycle/Migration/Outbox/SDK/runtime adapters, Core-scoped API/CLI, AppShell surfaces, metrics, security baseline, exact npm lock, frozen openJiuwen wheel, target-scoped Python lock matrix and SBOM. Local Python 3.11/3.14, schema-enabled, UI build/audit, HTTP scope/header and browser desktop/mobile checks have passing evidence; exact counts must be regenerated at commit/release time. Darwin CPython 3.11-3.13 and Linux x86_64/glibc 2.28+ have separate URL/SHA-256 closures; Linux install readback and real provider acceptance remain external gates.

Integration owner must not cherry-pick a domain candidate until a different reviewer returns PASS against the exact hash. After all C0/C1/C2/C3 reviews pass, merge to the integration branch in protocol order, mount domain router/CLI/AppShell factories, run cross-template and real-domain E2E, create MIS Artifact/Evaluation readbacks, then prepare the governed PR. External gates stay separate and cannot hide internal failures.

The candidate contains no release authorization. Replace source-commit placeholders and regenerate hashes only on the exact integration/RC commit.
