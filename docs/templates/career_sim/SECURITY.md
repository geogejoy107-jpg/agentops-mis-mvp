# Security model

- Workspace and action permissions are checked before every read/write/resume.
- Run/admin permissions default to ask/deny in the manifest; official external
  simulator access is high-risk and always approval-gated.
- IDs, idempotency keys and Core references use bounded allowlist grammars.
- SQLite values are parameterized; no user value becomes SQL or a shell command.
- Official modules require an explicit module name and exact version; missing or
  incompatible integrations fail closed without reference fallback.
- Observations omit future schedules/RNG state and are independently evaluated.
- Candidate memories require MIS Core Evidence refs and cannot become Canon in
  Career storage.
- Reports explicitly omit raw prompts/responses and credentials.
- Production authority, permission, PreparedAction, runtime, official monthly,
  terminal/export and lifecycle paths accept only C0 `payload + proof`
  envelopes verified by the operator-configured `TrustedCoreReceiptVerifier`.
  Purposes and full operation bindings are separated; revocation is checked on
  every verification. Structural callbacks and truth booleans fail closed.
- This package introduces no dependency and no secret/environment template.

Shared AppShell auth/session/CSRF, Template signature trust, runtime tool
allow/ask/deny and MIS PreparedAction/Approval remain C0 authority.
