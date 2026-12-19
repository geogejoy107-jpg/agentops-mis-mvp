# Release Evidence Packet

This packet defines the auditable release evidence shape for AgentOps MIS. It is
not a static generated artifact because the Exact RC SHA changes with every
commit. The authoritative packet is emitted at runtime by:

```bash
python3 scripts/release_evidence_packet_smoke.py
```

For a final RC candidate, first validate the deterministic state contract and
then run the stricter current-evidence gates:

```bash
python3 scripts/release_effective_state_smoke.py
python3 scripts/final_pack_closure_state_smoke.py
python3 scripts/current_release_authority_smoke.py --require-promotion-ready
python3 scripts/github_required_checks_smoke.py
python3 scripts/release_evidence_packet_smoke.py --require-clean --require-green-ci
python3 scripts/release_freeze_protocol_smoke.py --require-clean --require-green-ci --require-remote-checks
python3 scripts/merge_readiness_status_smoke.py
```

## Required Evidence

### Exact RC SHA

- Source: `git rev-parse HEAD`.
- The packet records the current branch, upstream ahead/behind counts and dirty
  working-tree entry count.
- The SHA must not be hand-copied into a tracked document as the release source
  of truth.

### CI Links and Status

- Checklist phrase: CI links and status.
- In GitHub Actions, the packet derives the run URL from `GITHUB_SERVER_URL`,
  `GITHUB_REPOSITORY` and `GITHUB_RUN_ID`.
- Outside CI, the packet may use `gh run list` to find a run for the current
  head SHA.
- Public GitHub Actions HTML is diagnostic-only. Even a page containing the
  full current HEAD SHA and a success label cannot establish canonical green
  CI because it does not prove the fixed workflow identity, event, attempt,
  branch, and complete required-job set.
- If no current-head run is available, the packet must say so and keep the
  release in local MVP / NOT_READY posture.
- Legacy merge evidence requires current-head CI with status `completed` and
  conclusion `success`; this cannot override a current platform
  `NOT_RELEASED` decision.

### Release Freeze And Required Checks

- Source: `docs/RELEASE_FREEZE_PROTOCOL.md`.
- Default check: `python3 scripts/release_freeze_protocol_smoke.py`.
- Strict check:
  `python3 scripts/release_freeze_protocol_smoke.py --require-clean --require-green-ci --require-remote-checks`.
- Required checks before merge are verified by
  `python3 scripts/github_required_checks_smoke.py`.
- The canonical required set is fixed in `scripts/github_ci_evidence.py` and
  includes both Template Platform Python versions, both exact-C0 Python
  versions, both runtime-compatibility versions, both Linux relay/systemd
  jobs, `Backend deterministic smokes`, and `UI build`. Ambient environment
  variables cannot reduce or redirect this set.
- In GitHub Actions, this smoke may report `ci_permission_limited` if the
  short-lived workflow token cannot read branch protection. That observation
  is diagnostic-only and the gate remains failed; final local review must use
  an authenticated `gh` session that can read the live protection rule.

### Merge Readiness State

- Source: `docs/V1_5_MERGE_READINESS_CHECKLIST.md`.
- Historical component check: `python3 scripts/merge_readiness_status_smoke.py`.
- Strict current-authority check:
  `python3 scripts/current_release_authority_smoke.py --require-promotion-ready`.
- Exact-checkout strict evidence check:
  `python3 scripts/release_evidence_packet_smoke.py --require-clean --require-green-ci`.
- The default check may pass while the branch is still `NOT_READY`; it proves
  that the checklist is honest, the final state matches the header state, and
  remaining blockers are explicit.
- The strict check must fail until the historical checklist component is
  `READY_TO_MERGE`, the working tree is clean, upstream is synchronized, the
  exact HEAD has green CI, no unchecked blocker remains, and the current
  platform exact matrix plus defect ledger permit promotion. The current
  `NOT_RELEASED` marker is an unconditional veto.

### Effective Release State

The checklist header and final-decision value are historical declarations. The
pure schema-v2 helper preserves their original deterministic behavior. Current
runtime reports embed that packet under `legacy_release_state`, then use the
schema-v3 current-authority binder for qualified current values. Its top level
stays `release_status=NOT_RELEASED` until a trusted post-release receipt is
verified, and it intentionally omits generic `eligible`, `ready_to_merge`, and
`blocking_reasons` fields.

The pure `build_legacy_merge_readiness_state` helper in
`scripts/release_effective_state.py` requires all eight of the following fixed,
ordered requirements before its historical packet emits `READY_TO_MERGE`:

```text
declared_release_status_ready
declared_final_state_ready
unchecked_count_zero
working_tree_clean
upstream_synchronized
ci_head_matches
ci_completed
ci_successful
```

Any false or unavailable legacy requirement is retained in the nested
`blocking_reasons` and makes that component `NOT_READY`. A default report may exit `0` for a
structurally valid but ineligible checkout; that success means the report was
produced correctly. The nested legacy packet retains
`effective_state=NOT_READY`, `eligible=false`, and its blocker list, while all
current decisions use qualified schema-v3 fields. Strict promotion flags fail
until their required runtime evidence is affirmative.

Canonical deterministic contract check:

```bash
python3 scripts/release_effective_state_smoke.py
```

This smoke exercises pure fixtures and proves the helper's fail-closed shape
and ordering. It does not inspect or prove the current checkout, current-head
CI, remote required-check enforcement, or live product behavior. Authenticated
remote required-check readback and separately authorized current-code live
proof therefore remain independent release requirements.

### Current Authority And Two Receipt Stages

`scripts/current_release_authority.py` binds the unchanged legacy packet to
`docs/templates/platform/EXACT_RELEASE_ACCEPTANCE_MATRIX_V1.md` and
`docs/templates/platform/DEFECT_LEDGER_V1.md`. Missing or duplicate markers,
malformed current rows, any open `CUR-*` defect, and `NOT_RELEASED` all fail
closed. The binder outputs the source hashes and safe IDs, never raw receipt
content.

The two receipt stages are intentionally different:

- `release_publish_authorized` accepts only an explicit external governed
  attestation bound to the frozen commit, tag, matrix hash, defect-ledger hash,
  release-evidence-manifest hash, artifact-manifest hash, action, canonical
  payload hash, references, and distinct identities, plus a trusted external
  verifier readback. Repository-tracked YAML/JSON, self-claimed booleans, and
  self-hashes are ignored as authority inputs.
- `final_receipt_verified` accepts only an explicit external receipt record
  after publish/install/deployment/readback. Its raw SHA-256 must match, its
  release-evidence and artifact manifest hashes must equal the pre-release
  frozen identity, and its
  closed Final Pack schema must contain every deployment, platform, domain,
  test, security, migration, MIS-dogfood, external-write, defect, docs, and
  checksum field, and every definition-of-finished value must pass. A separate
  trusted verifier sees the raw text, raw digest, and parsed observation. The
  receipt can support canonical promotion and `COMPLETE`; it never authorizes
  or retroactively legitimizes the first `gh release create`.

The honest sequence is fixed: freeze the release tree; generate artifact and
release-evidence manifests; obtain external pre-release authorization for that
frozen identity; publish; perform public asset redownload, install, deployment,
and health/version readback; then obtain and verify the external Final Pack
receipt. A later repository pointer may reference those external records, but
the tracked tree cannot contain a self-authorizing record for its own commit.

The default contract check is CI-safe and confirms the current
`NOT_RELEASED` veto:

```bash
python3 scripts/current_release_authority_smoke.py
```

`.github/workflows/private-host-release.yml` splits the read-only build job
from the `contents:write` publish job. The publish job uses a protected
Environment and reruns the exact commit/tag-bound strict authorization before
draft creation and again before public promotion. The Environment is a human
permission boundary, not receipt authentication. Because no trusted
MIS/OIDC/fixed-trust-root verifier adapter is wired yet, the production strict
gate exits nonzero before any release mutation. If an adapter is added, draft
cleanup is limited to the exact created release database ID carrying the
current run's unique ownership marker; create failure never infers ownership.
Public promotion then performs a
fresh release-state readback and download, requires exact asset-manifest
equality with both build and draft candidates, and installs from that public
download before recording success.

### Final Pack Closure Preflight

Ordinary effective `READY_TO_MERGE` is not a Final Production 4-Conversation
Pack completion verdict. The separate pure
`scripts/final_pack_closure_state.py` helper evaluates fixed internal, external,
and receipt requirement groups, exact-zero P0/P1/P2 counts, governed P3
disposition, lowercase exact integration/integration-test/main/main-test/
deployment/receipt commits, integration-to-main lineage-reference claims,
release-stage consistency, and the Final Pack's narrow
`BLOCKED_EXTERNALLY` and explicit `FAILED` contracts.

Receipt closure is deliberately two-stage. All internal and external gates can
make `receipt_issuance_eligible=true`, while `complete_eligible` additionally
requires a receipt-readback claim bound to the same exact commit. Missing
receipt evidence is not an external blocker. `BLOCKED_EXTERNALLY` preflight
eligibility instead requires all internal gates plus exactly one safe,
non-code-resolvable blocker. Its closed category, category-specific root,
exact open-key coverage, and bounded evidence-reference claim must all pass.
Generic test/code/merge failures cannot be relabeled as an external resource.

Integration tests bind the exact integration commit. Main tests, deployment,
and receipt bind the exact main release commit; the distinct integration commit
is retained with a closed source/relation lineage-reference claim instead of
assuming fast-forward history. Stage consistency prevents a pre-merge
resource blocker from coexisting with populated downstream main, lineage,
main-test, deployment, or malformed/premature receipt evidence. Canonical
pre-issuance receipt state is exact `verified=false` with a null receipt commit.
Caller-supplied booleans, hashes,
declarations, and evidence references are not
authenticated authority. Therefore this pure helper always emits
`final_state=null`, `candidate_state=NOT_RELEASED`, and
`authority.attained=false`, even when a target is preflight-eligible. A separate
governed writer/readback path must authenticate evidence and own any final
transition.

CI and clean-machine verification use only this non-strict advisory command:

```bash
python3 scripts/final_pack_closure_state_smoke.py
```

It uses conservative unverified defaults, returns a structurally valid
`NOT_RELEASED` packet, and performs no receipt issue, ledger write, provider
call, deployment, or canonical promotion. The following strict command is a
negative authority guard and must remain nonzero because the pure preflight
cannot attain a final state; it is intentionally excluded from CI. A separate
governed adapter/receipt-readback path is required for authoritative finalization:

```bash
python3 scripts/final_pack_closure_state_smoke.py --require-final-state COMPLETE
```

The complete contract and fixture matrix are documented in
`docs/FINAL_PACK_CLOSURE_PREFLIGHT_ACCEPTANCE.md`. Pure fixture success proves
the state-machine contract only; it does not establish current product,
external-resource, remote-check, deployment, or final-receipt evidence.

### Test Command List and Summary

Checklist phrase: Test command list and summary.

The packet includes the canonical command manifest used for release review:

- `python3 -m py_compile server.py agentops_mis_cli/*.py agentops_mis_core/*.py agentops_mis_runtime/*.py scripts/*.py && git diff --check`
- `python3 scripts/release_branch_control_smoke.py`
- `python3 scripts/release_freeze_protocol_smoke.py`
- `python3 scripts/github_ci_evidence_smoke.py`
- `python3 scripts/release_effective_state_smoke.py`
- `python3 scripts/final_pack_closure_state_smoke.py`
- `python3 scripts/current_release_authority_smoke.py`
- `python3 scripts/clean_machine_rc_smoke.py`
- `python3 scripts/run_local_stack_smoke.py`
- `python3 scripts/private_host_owner_browser_handoff_smoke.py`
- `python3 scripts/private_host_auth_workspace_ui_smoke.py`
- `python3 scripts/human_password_recovery_smoke.py`
- `python3 scripts/private_host_service_worker_presence_smoke.py`
- `python3 scripts/human_session_management_smoke.py`
- `python3 scripts/private_host_worker_machine_read_smoke.py`
- `python3 scripts/private_host_worker_ownership_smoke.py`
- `python3 scripts/private_host_rc_status_smoke.py`
- `python3 scripts/private_host_background_service_smoke.py`
- `python3 scripts/private_host_macos_launcher_smoke.py`
- `python3 scripts/release_evidence_packet_smoke.py`
- `python3 scripts/merge_readiness_status_smoke.py`
- `python3 scripts/v1_5_product_closure_evidence_smoke.py`
- `python3 scripts/enrollment_hosted_policy_ui_smoke.py`
- `python3 scripts/agent_gateway_scope_effects_ui_smoke.py`
- Manual current-code product evidence gate, intentionally not CI-backed:
  `python3 scripts/v1_5_current_code_product_evidence.py --base-url http://127.0.0.1:<current-code-port> --db-path /tmp/<current-code-agentops>.db --confirm-live`
- Manual product-readiness gate, intentionally not CI-backed:
  `python3 scripts/customer_worker_real_runtime_acceptance.py --confirm-live --adapter hermes --adapter openclaw`
- Manual governed local harness live gate, intentionally not CI-backed:
  `python3 scripts/local_harness_governed_live_acceptance.py --adapter openclaw --confirm-live --auto-service-closure`
- CI-safe governed local harness preview:
  `python3 scripts/local_harness_governed_live_acceptance_smoke.py`
- `python3 scripts/customer_worker_hermes_retry_gateway_smoke.py`
- `python3 scripts/hermes_http_error_redaction_smoke.py`
- `python3 scripts/redaction_policy_smoke.py`
- `python3 scripts/sqlite_pragmas_smoke.py`
- `python3 scripts/module_boundary_smoke.py`
- `python3 scripts/read_model_cache_smoke.py`
- `python3 scripts/open_source_adoption_boundary_smoke.py`
- `python3 scripts/open_source_adoption_packet_spec_smoke.py`
- `python3 scripts/open_source_adoption_packet_catalog_smoke.py`
- `python3 scripts/open_source_mainline_governance_smoke.py`
- `python3 scripts/harness_engineering_control_plane_smoke.py`
- `python3 scripts/harness_engineering_execution_constraints_smoke.py`
- `python3 scripts/harness_engineering_product_constraints_smoke.py`
- `python3 scripts/harness_style_agentops_operating_spec_smoke.py`
- `python3 scripts/local_task_harness_smoke.py`
- `python3 scripts/agent_task_harness_engineering_spec_smoke.py`
- `python3 scripts/local_harness_proof_readback_smoke.py`
- `python3 scripts/spatial_research_semantic_contract_smoke.py`
- `python3 scripts/spatial_zone_authority_readback_smoke.py`
- `python3 scripts/commercial_config_boundary_smoke.py`
- `python3 scripts/commercial_config_status_smoke.py`
- `python3 scripts/commercial_config_status_ui_smoke.py`
- `python3 scripts/commercial_config_operator_action_ui_smoke.py`
- `python3 scripts/commercial_evidence_packet_index_smoke.py`
- `python3 scripts/commercial_current_evidence_status_smoke.py`
- `python3 scripts/commercial_handoff_status_smoke.py`
- `python3 scripts/commercial_promotion_preflight_smoke.py`
- `python3 scripts/commercial_promotion_packet_smoke.py`
- `python3 scripts/commercial_receipt_plan_smoke.py`
- `python3 scripts/commercial_receipt_recording_smoke.py`
- `python3 scripts/commercial_rerun_bundle_preview_smoke.py`
- `python3 scripts/commercial_confirmed_receipt_recording_smoke.py`
- `python3 scripts/commercial_receipt_prepared_action_binding_smoke.py`
- `python3 scripts/commercial_prepared_action_execution_receipt_smoke.py`
- `python3 scripts/commercial_migration_breakdown_smoke.py`
- `python3 scripts/external_connector_runtime_inventory_smoke.py`
- `python3 scripts/sqlite_concurrency_smoke.py`
- `python3 scripts/secret_scan_smoke.py`
- `python3 scripts/license_provenance_smoke.py`
- `python3 scripts/public_claims_release_gate_smoke.py`
- `python3 scripts/redaction_fuzz_smoke.py`
- `python3 scripts/shared_mode_local_write_guard_smoke.py`
- `python3 scripts/automatic_plan_evidence_workflow_smoke.py`
- `python3 scripts/migration_rollback_smoke.py`
- `python3 scripts/memory_workspace_authority_migration_smoke.py`
- `python3 scripts/approval_semantics_boundary_smoke.py`
- `python3 scripts/agent_plan_quality_smoke.py`
- `python3 scripts/knowledge_retrieval_quality_smoke.py`
- `python3 scripts/worker_knowledge_evidence_consumption_smoke.py`
- `python3 scripts/worker_intake_auto_plan_smoke.py`
- `python3 scripts/worker_prompt_profile_smoke.py`
- `python3 scripts/work_delivery_graph_readback_smoke.py`
- `python3 scripts/commander_repo_map_smoke.py`
- `python3 scripts/commander_coding_project_template_smoke.py`
- `python3 scripts/commander_coding_workspace_smoke.py`
- `python3 scripts/commander_lane_packet_smoke.py`
- `python3 scripts/operator_command_center_smoke.py`
- `python3 scripts/commander_work_package_plan_smoke.py`
- `python3 scripts/commander_work_package_dispatch_smoke.py`
- `python3 scripts/commander_work_package_batch_dispatch_smoke.py`
- `python3 scripts/commander_integration_inbox_smoke.py --base-url "$AGENTOPS_BASE_URL" --db-path "$AGENTOPS_DB_PATH"`
- `python3 scripts/local_coding_project_template_smoke.py`
- `python3 scripts/ai_employees_responsiveness_smoke.py`
- `python3 scripts/operator_action_queue_ui_smoke.py`
- `python3 scripts/worker_console_ui_smoke.py`
- `python3 scripts/customer_dispatch_desk_ui_smoke.py`
- `python3 scripts/commander_team_board_ui_smoke.py`
- `python3 scripts/operator_advance_loop_smoke.py`
- `python3 scripts/operator_loop_control_smoke.py`
- `python3 scripts/operator_loop_bootstrap_smoke.py`
- `python3 scripts/operator_loop_bootstrap_api_ui_smoke.py`
- `python3 scripts/operator_loop_driver_smoke.py`
- `python3 scripts/operator_loop_driver_dogfood_smoke.py`
- `python3 scripts/operator_loop_launch_packet_smoke.py`
- `python3 scripts/operator_agent_loop_handoff_smoke.py`
- `python3 scripts/operator_loop_supervision_smoke.py`
- `python3 scripts/operator_loop_supervision_consumption_smoke.py`
- `python3 scripts/operator_service_closure_cli_smoke.py`
- `python3 scripts/operator_service_closure_fast_smoke.py`
- `python3 scripts/run_start_loop_supervision_gate_smoke.py`
- `python3 scripts/run_start_work_packet_decision_gate_smoke.py`
- `python3 scripts/operator_evidence_report_smoke.py`
- `python3 scripts/operator_live_product_readiness_smoke.py`
- `python3 scripts/local_runtime_identity_smoke.py`
- `python3 scripts/agentops_cli_connection_hint_smoke.py`
- `python3 scripts/task_detail_evidence_ui_smoke.py`
- `python3 scripts/run_ledger_evidence_ui_smoke.py`
- `python3 scripts/run_detail_evidence_ui_smoke.py`
- `python3 scripts/security_production_readiness_smoke.py --base-url "$AGENTOPS_BASE_URL"`
- `python3 scripts/agentops_doctor_smoke.py`
- `python3 scripts/agent_plan_integrity_smoke.py --base-url "$AGENTOPS_BASE_URL"`
- `python3 scripts/run_start_plan_gate_smoke.py --base-url "$AGENTOPS_BASE_URL"`
- `python3 scripts/operator_runtime_doctor_smoke.py`
- `python3 scripts/operator_start_check_api_smoke.py`
- `python3 scripts/operator_start_check_smoke.py --base-url "$AGENTOPS_BASE_URL" --adapter hermes --adapter openclaw`
- `python3 scripts/operator_execution_mode_smoke.py`
- `python3 scripts/runtime_capability_manifest_smoke.py --base-url "$AGENTOPS_BASE_URL"`
- `python3 scripts/runtime_connector_trust_smoke.py --base-url "$AGENTOPS_BASE_URL"`
- `python3 scripts/runtime_connector_trust_ui_smoke.py`
- `python3 scripts/worker_fleet_hygiene_smoke.py --base-url "$AGENTOPS_BASE_URL"`
- `python3 scripts/prepared_action_approval_wall_smoke.py --base-url "$AGENTOPS_BASE_URL"`
- `python3 scripts/high_risk_toolcall_prepared_action_gate_smoke.py --base-url "$AGENTOPS_BASE_URL"`
- `python3 scripts/worker_external_write_preflight_gate_smoke.py`
- `python3 scripts/runtime_probe_prepared_action_gate_smoke.py`
- `python3 scripts/customer_worker_external_write_gate_smoke.py`
- `python3 scripts/generic_external_side_effect_gate_smoke.py --base-url "$AGENTOPS_BASE_URL"`
- `python3 scripts/agent_gateway_runtime_event_smoke.py --base-url "$AGENTOPS_BASE_URL"`
- `python3 scripts/worker_adapter_retry_smoke.py --base-url "$AGENTOPS_BASE_URL"`
- `python3 scripts/codex_worker_adapter_smoke.py`
- `python3 scripts/codex_workspace_write_smoke.py --base-url "$AGENTOPS_BASE_URL"`
- `python3 scripts/agent_gateway_knowledge_scope_smoke.py`
- `python3 scripts/knowledge_scope_policy_smoke.py`
- `python3 scripts/agent_gateway_reviewable_lists_smoke.py --base-url "$AGENTOPS_BASE_URL"`
- `python3 scripts/safe_closure_evidence_packet_smoke.py`
- `python3 scripts/delivery_approval_manifest_gate_smoke.py`
- `python3 scripts/workspace_isolation_smoke.py --base-url "$AGENTOPS_BASE_URL"`
- `python3 scripts/protected_live_runtime_ids_smoke.py`
- `cd ui/start-building-app && npm ci && npm run build`

The smoke verifies each CI command is backed by `.github/workflows/ci.yml` and
that referenced script files exist. `customer_worker_hermes_retry_gateway_smoke`
uses a deterministic loopback OpenAI-compatible gateway to prove retry metadata
is wired through the real customer-worker Hermes adapter path; it is still not
live product-readiness proof. Manual-live commands are tracked in the packet but
intentionally excluded from CI because they call real local Hermes/OpenClaw
runtimes and require explicit operator confirmation.

`hermes_http_error_redaction_smoke` proves an upstream Hermes HTTP failure keeps
its status, retry policy, and response hash while omitting the response body
from worker evidence.

### Manual Live Product Evidence

CI/offline smokes prove merge hygiene and regression coverage; they do not prove
product readiness by themselves. Product-readiness, demo, dogfood, or
customer-usefulness claims require current manual live evidence when local
Hermes/OpenClaw are available and authorized:

```bash
python3 scripts/v1_5_current_code_product_evidence.py \
  --base-url http://127.0.0.1:<current-code-port> \
  --db-path /tmp/<current-code-agentops>.db \
  --confirm-live

python3 scripts/customer_worker_real_runtime_acceptance.py \
  --confirm-live \
  --adapter hermes \
  --adapter openclaw

python3 scripts/v1_5_live_product_readiness_smoke.py \
  --require-adapter hermes \
  --require-adapter openclaw
```

Canonical combined current-code proof command:
`python3 scripts/v1_5_current_code_product_evidence.py --base-url http://127.0.0.1:<current-code-port> --db-path /tmp/<current-code-agentops>.db --confirm-live`.
This command rebuilds knowledge evidence, runs Commander synthesis, executes
confirmed Hermes/OpenClaw customer-worker acceptance, verifies live readback,
exercises the remote/scoped worker mock fallback with short-lived session
launch-packet evidence, and finishes with non-live local acceptance.

Canonical read-only proof command:
`python3 scripts/v1_5_live_product_readiness_smoke.py --require-adapter hermes --require-adapter openclaw`.

The release note or handoff must cite the resulting Hermes/OpenClaw run IDs and
artifact IDs. The read-only live product-readiness smoke must report
`product_readiness_proof:true`; it only reads the MIS ledger and does not call
Hermes/OpenClaw. Mock-only evidence must be described as CI/offline fallback,
not as product-level completion.

When the current-code server uses an isolated SQLite database, pass the matching
`--db-path`; some server-backed smokes verify ledger rows directly and will read
the default repo DB otherwise.

Server-backed commands, including
`python3 scripts/local_coding_project_template_smoke.py`,
`python3 scripts/enrollment_launch_steps_smoke.py --base-url "$AGENTOPS_BASE_URL"`,
and `python3 scripts/remote_launch_packet_worker_smoke.py --base-url "$AGENTOPS_BASE_URL"`,
require a running AgentOps MIS server selected by `AGENTOPS_BASE_URL`. The
GitHub Actions backend suite starts an isolated `127.0.0.1:8787` server with a
temporary SQLite database and live Hermes/OpenClaw/Dify/Notion disabled before
running them. The enrollment/remote-worker smokes prove that launch packets
contain preview-first service-control commands, omit raw tokens, mint
short-lived sessions, and can write scoped worker evidence.

### Clean-Machine RC

Checklist phrase: clean-machine RC.

`python3 scripts/clean_machine_rc_smoke.py` clones the exact current HEAD into a
temporary directory, rejects tracked runtime/generated files, uses isolated
SQLite state, verifies source-package installation including `agentops --help`
and `agentops-worker --help`, runs release gates, creates a safe closure packet
with submitted/verified Agent Plan evidence, starts a reset local server, and
checks the read-only delivery board. The UI build remains covered by the
dedicated CI `UI build` job and by the packet's canonical command manifest.

## Forbidden Evidence

Never include raw credentials, private prompts, raw model responses, customer
document bodies, local databases, private transcripts, or unsafe runtime logs in
release evidence. The packet output must stay summary-only and token-omitted.
