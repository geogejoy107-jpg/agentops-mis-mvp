# Template Platform API and CLI v1

Status: candidate, API prefix `/api/v1/templates`, CLI prefix `agentops template`.

Reads include catalog/resolution, installations, profiles, operations, migration plans/backups, runtime request/health, platform health and workspace metrics. Writes include manifest/profile registration, lifecycle prepare/approval/execute/restore, and runtime start/interrupt/wait-approval/resume/cancel/reconcile.

Machine callers need `templates:read` or `templates:write`; browser callers use the existing human session, Origin and CSRF controls. All IDs are workspace-scoped. Lifecycle approval/execution and runtime resume require exact Core Run, Approval and PreparedAction readback; lifecycle prepare/execute/restore additionally require an Audit whose entity is the exact Run, and execution binds any Artifact IDs to that Run. The prepare response returns the required PreparedAction workspace/run/requester/action type/target/action hash tuple.

The Template Platform catalog includes a governed lifecycle console backed by these same routes. It prepares a non-mutating operation, displays the exact action hash and PreparedAction requirement, and can create the exact Core Approval + PreparedAction through `POST /operations/:id/governance/prepare`. The operator reviews that item in the normal Core Approvals inbox, binds the approved ID, optionally attaches Run-owned Artifact IDs, then executes and reads back the receipt. Failed migrations expose the explicit `/operations/:id/restore` path. A successful lifecycle transaction atomically consumes the exact Core PreparedAction; replay returns the existing receipt instead of repeating the side effect. The same console exposes reference-only openJiuwen start/interrupt/cancel/reconcile controls; approval wait/resume still requires the Core approval workflow.

Typical flow:

```text
agentops template catalog
agentops template register-manifest --file manifest.json
agentops template register-profile --file profile.json
agentops template prepare ... --run-id RUN --audit-id AUDIT
agentops template bind-approval --operation-id OP --approval-id APPROVAL
agentops template execute --operation-id OP --run-id RUN --audit-id AUDIT
agentops template operation --operation-id OP
agentops template metrics
```

Errors use the stable `template.*` enum. After a timeout, read back operation/runtime state before retrying. Do not interpret HTTP transport success as domain completion; require machine receipt and readback hashes.
