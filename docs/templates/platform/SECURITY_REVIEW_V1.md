# Template Platform v1 Security Review

Scope: C0 Template Platform candidate, Python stdlib HTTP/SQLite backend and
React/Vite Template surfaces. Review basis: frozen final pack security gates and
the local JavaScript/TypeScript React security guidance. Status: implementation
review pending independent verifier; this document is not a release approval.

## Executive summary

Local implementation review has not identified an unresolved P0/P1 in the C0
paths after the current fixes; independent exact-hash review remains mandatory
and can override this assessment. Server authorization, workspace scope, exact action binding, Artifact integrity,
migration restore and runtime approval use negative tests. Browser API traffic is
same-origin and state-changing requests inherit the existing CSRF token flow.
Dependency audit currently reports zero known npm vulnerabilities.

## Closed findings

### SEC-001 — High — machine Template routes needed explicit authorization

Template API/CLI traffic now uses the dedicated `templates:read` and
`templates:write` Agent Gateway scopes. Global keys, scoped tokens and sessions
still go through Core authentication; workspace and actor come from the verified
context. Human browser paths remain subject to Core session and CSRF controls.

### SEC-002 — Medium — configurable browser destinations were not constrained

The live API base now must resolve to the current origin. Configured external
Star Office links pass a strict HTTPS allowlist, with HTTP accepted only for
loopback development. Invalid links remain hidden; external windows use
`noopener,noreferrer`.

### SEC-003 — Medium — production app responses lacked visible browser headers

The stdlib server now sends CSP, `nosniff`, anti-framing, no-referrer and a
restrictive Permissions Policy. Scripts and network connections are same-origin.
`style-src 'unsafe-inline'` is a documented compatibility exception for the
existing React inline-style design system; `unsafe-eval` and inline scripts are
not allowed.

### SEC-004 — High — failed migration could lose its own backup

Migration backups now commit before the mutable transaction. Plans bind direct
migration IDs and checksums; readback and receipt hashes persist. Restore requires
the original approved action/Run/Audit and is single-use. Tests force an apply
failure and verify that the backup survives and restores exact pre-state.

## Reviewed non-findings and boundaries

- No shell, subprocess, filesystem path or arbitrary package-URI execution is
  present in C0 Template Runtime code.
- Runtime provider results containing raw prompt/response/secret/token fields
  fail closed and those values are not persisted.
- The shared chart helper contains a static CSS-string React escape hatch, but
  it has no current call sites and no demonstrated untrusted input path. It must
  be re-reviewed before accepting dynamic chart configuration.
- The CSP header is emitted by the included server. Any alternate CDN/edge must
  preserve or strengthen it; runtime-header verification remains a release gate.
- `recharts` 2.x reports an upstream maintenance deprecation but no current npm
  vulnerability. A version-3 migration is backlog work and must not be performed
  blindly during release freeze.
- Real openJiuwen, SSH/Slurm, official simulator/data and production deployment
  acceptance remain external evidence gates; no mock or fixture can satisfy them.
