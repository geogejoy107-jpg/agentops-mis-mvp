# Template Authoring Guide v1

Status: candidate; the frozen source of truth is `template_runtime/platform-contract-v1.json`.

1. Start from `template-manifest/v1` and use one lowercase `template_id` namespace for every workflow, agent, skill, tool, policy, evaluator, UI, API, CLI, report, export and migration ID.
2. Keep Core authority in MIS: do not create replacement Workspace, Project, Task, Plan, Run, PreparedAction, Approval, Artifact, Evaluation, Memory review, Audit, Identity, Permission or outbox ledgers.
3. Register implementations through `TemplateSDK`. Entry point, version and contract version must exactly match the validated manifest.
4. Domain writes must accept injected Core adapters. Append a `template-event/v1` envelope through `CoreTransactionalOutboxAdapter` inside the same business transaction.
5. Declare exact tool risk, side effect and approval behavior. Missing permissions deny; `ask` maps to Core PreparedAction plus Approval.
6. Runtime inputs and outputs are references and schemas, not raw prompts/responses. Bind provider, model, policy hash, Run, Agent, Artifact and idempotency key.
7. Migrations must name source/target versions, checksum and reversibility. Use the frozen restart-safe migration port; never keep backup authority only in memory.
8. Memory output is candidate-only until Core review. Cross-template/shared memory is denied unless an explicit policy permits it.

Required tests cover schema/semantics, namespace and authority, Core relationships, permission negatives, transaction failure, restart/readback, migration restore, runtime false-success denial, API/CLI/UI paths, secrets, budgets and external-gate truthfulness.
