# Change Request — mount Quant callable registrations in C0

Status: local unsubmitted request document; no governed ChangeRequest or receipt
exists, and no shared files were changed by C3.

- Governed ChangeRequest ID: `null`
- Governed receipt ID: `null`
- MIS write: not authorized / not performed

The Quant package now exports concrete registrations instead of descriptors:

- `templates.quant_research.entrypoints:api_route` returns
  `register_api_routes`;
- `templates.quant_research.entrypoints:cli_command` returns
  `register_cli_commands`;
- `templates.quant_research.entrypoints:migration` returns
  `QuantTemplateMigrationAdapter`;
- `templates.quant_research.entrypoints:workflow` returns
  `QuantResearchService`;
- `templates.quant_research.entrypoints:ui_extension` returns all 18 surfaces.

C0 integration must:

1. instantiate these factories with Core authorize, PreparedAction, Artifact,
   Evaluation, Audit, lifecycle-receipt, memory and runtime adapters;
2. mount API handlers at `/api/v1/templates/quant_research/*`;
3. bind `agentops template quant-research *` to the exported API operations;
4. mount `QuantResearchExtension.tsx` beneath the shared AppShell at
   `/solutions/quant_research/*`;
5. verify workspace denial, PreparedAction approval/consume-once, deep links,
   recovery, degraded runtime and evidence panels in a browser E2E;
6. prove no broker-order route/tool is mounted;
7. record the shared integration commit, CI run and browser evidence in MIS.

Acceptance requires the shared router/CLI/AppShell tests plus a real browser
readback. C3 unit tests do not claim this shared mount is already complete.
