#!/usr/bin/env python3
"""Verify the historical v1.5 items retain component-evidence coverage.

This is a static, CI-safe evidence matrix. It does not prove every runtime path
or current release readiness; it preserves traceability between the superseded
v1.5 plan and implementation checks that remain useful.
"""
from __future__ import annotations

import json
import re
from pathlib import Path


ROOT = Path(__file__).resolve().parents[1]
SPEC = ROOT / "docs" / "V1_5_EIGHT_PRODUCT_CLOSURE_SPEC.md"
RELEASE_EVIDENCE = ROOT / "scripts" / "release_evidence_packet_smoke.py"
CI_WORKFLOW = ROOT / ".github" / "workflows" / "ci.yml"

SECRET_PATTERNS = [
    re.compile(r"agtok_[A-Za-z0-9_]+"),
    re.compile(r"agtsess_[A-Za-z0-9_]+"),
    re.compile(r"sk-[A-Za-z0-9]{20,}"),
    re.compile(r"ntn_[A-Za-z0-9]{8,}"),
    re.compile(r"Bearer\s+[A-Za-z0-9._~+/=-]+"),
]


def read(path: str) -> str:
    return (ROOT / path).read_text(encoding="utf-8")


def exists(path: str) -> bool:
    return (ROOT / path).exists()


def require(condition: bool, message: str, failures: list[str]) -> None:
    if not condition:
        failures.append(message)


def has_all(text: str, markers: list[str]) -> bool:
    return all(marker in text for marker in markers)


def item(
    item_id: str,
    title: str,
    *,
    docs: list[str],
    scripts: list[str],
    source_markers: dict[str, list[str]],
) -> dict:
    failures: list[str] = []
    for path in docs:
        require(exists(path), f"{item_id} missing doc {path}", failures)
    for path in scripts:
        require(exists(path), f"{item_id} missing script {path}", failures)
    for path, markers in source_markers.items():
        if not exists(path):
            failures.append(f"{item_id} missing source {path}")
            continue
        text = read(path)
        for marker in markers:
            require(marker in text, f"{item_id} source {path} missing marker {marker!r}", failures)
    return {
        "id": item_id,
        "title": title,
        "docs": docs,
        "scripts": scripts,
        "sources": sorted(source_markers),
        "ok": not failures,
        "failures": failures,
    }


def main() -> int:
    failures: list[str] = []
    spec_text = SPEC.read_text(encoding="utf-8")
    release_text = RELEASE_EVIDENCE.read_text(encoding="utf-8")
    ci_text = CI_WORKFLOW.read_text(encoding="utf-8")

    require(SPEC.exists(), "closure spec missing", failures)
    require("SUPERSEDED_PROJECT_HISTORY" in spec_text, "closure spec must be explicitly superseded", failures)
    require("docs/templates/platform/EXACT_RELEASE_ACCEPTANCE_MATRIX_V1.md" in spec_text, "closure spec missing current exact-matrix pointer", failures)
    require("docs/templates/platform/DEFECT_LEDGER_V1.md" in spec_text, "closure spec missing current defect-ledger pointer", failures)
    require("docs/templates/platform/DECISIONS_AND_BACKLOG_V1.md" in spec_text, "closure spec missing current decisions pointer", failures)
    require(has_all(spec_text, [f"### {i}. " for i in range(1, 9)]), "closure spec must keep all eight numbered items", failures)

    items = [
        item(
            "1_worker_loop",
            "Real Long-Running Agent Worker",
            docs=["docs/V1_5_AGENT_WORKER_LOOP_SPEC.md", "docs/V1_5_AGENT_WORKER_ACCEPTANCE.md"],
            scripts=[
                "scripts/agent_worker.py",
                "scripts/agentops_worker_status_smoke.py",
                "scripts/agentops_worker_daemon_cli_smoke.py",
                "scripts/worker_daemon_resilience_smoke.py",
                "scripts/worker_fleet_hygiene_smoke.py",
            ],
            source_markers={
                "server.py": ["/api/workers/status", "/api/workers/local/start", "/api/workers/local/stop"],
                "agentops_mis_cli/agentops.py": ["worker_status", "cmd_worker_preflight", "cmd_worker_hygiene"],
            },
        ),
        item(
            "2_runtime_adapter_loop",
            "OpenClaw / Hermes Adapter Loop",
            docs=["docs/HERMES_OPENCLAW_LOOP_RUNBOOK.md", "docs/REMOTE_WORKER_OPERATIONS_RUNBOOK.md"],
            scripts=[
                "scripts/agent_worker.py",
                "scripts/hermes_openclaw_loop.py",
                "scripts/hermes_openclaw_loop_smoke.py",
                "scripts/runtime_capability_manifest_smoke.py",
                "scripts/runtime_connector_trust_smoke.py",
                "scripts/runtime_connector_trust_ui_smoke.py",
                "scripts/worker_adapter_readiness_smoke.py",
                "scripts/v1_5_live_product_readiness_smoke.py",
                "scripts/worker_prompt_profile_smoke.py",
            ],
            source_markers={
                "agentops_mis_cli/worker.py": ["--adapter", "hermes", "openclaw", "select_task_prompt_profile", "prompt_profile_hash"],
                "server.py": ["runtime_connector_trust_blocked", "runtime-capability-manifest-v1"],
                "ui/start-building-app/src/app/components/pages/RuntimeConnectors.tsx": ["runtime-connector-trust-impact", "liveWorkerGate", "auditRefs"],
            },
        ),
        item(
            "3_cli_package",
            "Installable CLI Package",
            docs=["docs/AGENT_GATEWAY_CLI_SPEC.md", "docs/REMOTE_WORKER_OPERATIONS_RUNBOOK.md"],
            scripts=[
                "scripts/agentops",
                "scripts/install_agentops_cli.py",
                "scripts/agentops_cli_install_smoke.py",
                "scripts/agentops_pip_install_smoke.py",
                "scripts/agentops_doctor_smoke.py",
            ],
            source_markers={
                "pyproject.toml": ["agentops", "agentops-mis-cli"],
                "agentops_mis_cli/agentops.py": ["def main", "worker", "enrollment"],
            },
        ),
        item(
            "4_remote_agent_entry",
            "Remote Agent Entry Shape",
            docs=["docs/AGENT_GATEWAY_CLI_SPEC.md", "docs/REMOTE_WORKER_OPERATIONS_RUNBOOK.md"],
            scripts=[
                "scripts/remote_worker_product_acceptance.py",
                "scripts/remote_agent_token_worker_smoke.py",
                "scripts/remote_launch_packet_worker_smoke.py",
                "scripts/enrollment_policy_preview_smoke.py",
                "scripts/enrollment_hosted_policy_ui_smoke.py",
                "scripts/agent_gateway_scope_effects_ui_smoke.py",
                "scripts/workspace_isolation_smoke.py",
            ],
            source_markers={
                "server.py": ["/api/agent-gateway/enrollment/create", "/api/agent-gateway/session/create", "deployment_policy", "workspace_id"],
                "agentops_mis_cli/agentops.py": ["cmd_enrollment_create", "session/create"],
                "ui/start-building-app/src/app/components/pages/AIEmployees.tsx": ["hosted-enrollment-policy-gate", "createEnrollmentBlockedByPolicy", "agent-gateway-scope-effects", "agent-gateway-worker-scope-readiness"],
            },
        ),
        item(
            "5_security_boundary",
            "MVP Security Boundary",
            docs=["docs/PUBLIC_CLAIMS_AND_LIMITATIONS.md", "docs/V1_5_AGENT_GATEWAY_HARDENING_OBJECTIVE.md"],
            scripts=[
                "scripts/redaction_policy_smoke.py",
                "scripts/redaction_fuzz_smoke.py",
                "scripts/secret_scan_smoke.py",
                "scripts/shared_mode_local_write_guard_smoke.py",
                "scripts/external_connector_runtime_inventory_smoke.py",
            ],
            source_markers={
                "server.py": ["redact", "local_ui_write_admin_auth_required", "prepared_action"],
                ".gitignore": ["agentops_mis.db", ".agentops_runtime"],
            },
        ),
        item(
            "6_ui_operation_loop",
            "UI Operation Loop",
            docs=["docs/PIXEL_OPERATING_MAP_SPEC.md", "docs/DEMO_VIDEO_SCRIPT.md"],
            scripts=[
                "scripts/operator_runtime_doctor_smoke.py",
                "scripts/operator_start_check_api_smoke.py",
                "scripts/operator_start_check_smoke.py",
                "scripts/operator_execution_mode_smoke.py",
                "scripts/operator_loop_launch_packet_smoke.py",
                "scripts/operator_action_queue_ui_smoke.py",
                "scripts/worker_console_ui_smoke.py",
                "scripts/commander_team_board_ui_smoke.py",
                "scripts/operator_advance_loop_smoke.py",
                "scripts/ai_employees_responsiveness_smoke.py",
                "scripts/production_security_warning_ui_smoke.py",
                "scripts/real_runtime_ui_confirm_smoke.py",
            ],
            source_markers={
                "server.py": ["/api/operator/runtime-doctor", "/api/operator/start-check", "/api/operator/execution-mode", "operator_runtime_doctor", "operator_start_check", "operator_execution_mode"],
                "agentops_mis_cli/agentops.py": ["operator_runtime_doctor", "operator_start_check", "operator_execution_mode", "runtime-doctor", "start-check", "execution-mode"],
                "ui/start-building-app/src/app/components/pages/AIEmployees.tsx": ["operator_loop_launch_packet", "operator_runtime_doctor", "operatorExecutionMode", "receipt_state", "Worker Fleet", "operatorHealthLoopControl", "commander-team-board", "workerRuntimeSummary", "worker_runtime_summary_ready"],
                "ui/start-building-app/src/app/components/pages/WorkerConsole.tsx": ["Worker Control Console", "loadWorkerStatus", "loadWorkerAdapterReadiness", "loadWorkerFleetHygiene", "applyWorkerFleetHygiene", "worker-fleet-hygiene-panel", "dispatchLocalWorkerOnce", "startLocalWorkerDaemon", "liveBlocked"],
                "ui/start-building-app/src/app/data/liveApi.ts": ["loadOperatorLoopLaunchPacket", "loadOperatorRuntimeDoctor", "loadOperatorExecutionMode", "loadWorkerStatus", "loop_control", "loadCommanderProjectBoard", "worker_runtime_summary"],
            },
        ),
        item(
            "7_customer_task_usefulness",
            "Customer-Task Usefulness",
            docs=["docs/AI_KNOWLEDGE_BASE_BOT_DEMO.md", "docs/CUSTOMER_LOCAL_DEPLOYMENT_RUNBOOK.md"],
            scripts=[
                "scripts/kb_bot_demo_smoke.py",
                "scripts/kb_bot_workflow_api_smoke.py",
                "scripts/customer_task_template_smoke.py",
                "scripts/customer_project_report_smoke.py",
                "scripts/customer_delivery_boundary_smoke.py",
                "scripts/delivery_approval_manifest_gate_smoke.py",
                "scripts/customer_dispatch_desk_ui_smoke.py",
                "scripts/task_detail_evidence_ui_smoke.py",
                "scripts/run_detail_evidence_ui_smoke.py",
            ],
            source_markers={
                "server.py": ["/api/workflows/customer-task-templates", "/api/workflows/customer-projects", "report-artifact"],
                "ui/start-building-app/src/app/App.tsx": ["CustomerDispatchDesk", "/workspace/dispatch"],
                "ui/start-building-app/src/app/components/layout/Sidebar.tsx": ["dispatchDesk", "/workspace/dispatch", "派活台"],
                "ui/start-building-app/src/app/components/pages/WorkspaceHome.tsx": ["/workspace/dispatch", "Dispatch customer task"],
                "ui/start-building-app/src/app/components/pages/CustomerDispatchDesk.tsx": ["CustomerDispatchPanel", "loadAgents(metrics)", "loadDashboard()", "confirm_run", "prepared-action"],
                "ui/start-building-app/src/app/components/pages/PixelOffice.tsx": ["CustomerDispatchPanel"],
                "ui/start-building-app/src/app/components/pages/TaskDetail.tsx": [
                    "Delivery Evidence Summary",
                    "交付证据摘要",
                    "evidenceCounts",
                    "Execution Posture",
                    "执行状态",
                    "task-detail-execution-posture",
                ],
                "ui/start-building-app/src/app/components/pages/RunDetail.tsx": [
                    "Run Evidence Chain",
                    "run-detail-evidence-chain",
                    "evidenceChainStatus",
                    "runtimeEvidenceStatus",
                ],
                "ui/start-building-app/src/app/components/pixel/CustomerDispatchPanel.tsx": [
                    "loadCustomerTaskTemplates",
                    "loadOperatorExecutionMode",
                    "pixel-customer-execution-mode",
                    "runCustomerTaskTemplateWorkflow",
                    "submitCustomerTaskTemplateJob",
                ],
                "ui/start-building-app/src/app/data/liveApi.ts": [
                    "/workflows/customer-task-templates",
                    "/workflows/customer-task-templates/run",
                    "/workflows/customer-task-templates/submit",
                ],
            },
        ),
        item(
            "8_productization_track",
            "Productization Track",
            docs=[
                "docs/PRODUCT_USAGE_AND_ACTOR_MODEL.md",
                "docs/CUSTOMER_LOCAL_DEPLOYMENT_RUNBOOK.md",
                "docs/RELEASE_EVIDENCE_PACKET.md",
                "docs/V1_5_MERGE_READINESS_CHECKLIST.md",
            ],
            scripts=[
                "scripts/agentops_local_backup.py",
                "scripts/agentops_local_backup_smoke.py",
                "scripts/release_evidence_packet_smoke.py",
                "scripts/merge_readiness_status_smoke.py",
                "scripts/github_required_checks_smoke.py",
                "scripts/open_source_adoption_boundary_smoke.py",
                "scripts/v1_5_live_product_readiness_smoke.py",
            ],
            source_markers={
                "docs/V1_5_MERGE_READINESS_CHECKLIST.md": ["READY_TO_MERGE", "Backend deterministic smokes", "UI build"],
                "docs/OPEN_SOURCE_ADOPTION_BOUNDARY_SPEC.md": ["first-party AgentOps MIS code", "MIS authority"],
            },
        ),
    ]

    for row in items:
        failures.extend(row["failures"])

    command = "python3 scripts/v1_5_product_closure_evidence_smoke.py"
    require(command in release_text, "release evidence packet missing product closure evidence smoke", failures)
    require(command in ci_text, "CI workflow missing product closure evidence smoke", failures)
    operator_ui_command = "python3 scripts/operator_action_queue_ui_smoke.py"
    require(operator_ui_command in release_text, "release evidence packet missing operator action queue UI smoke", failures)
    require(operator_ui_command in ci_text, "CI workflow missing operator action queue UI smoke", failures)
    advance_loop_command = "python3 scripts/operator_advance_loop_smoke.py"
    require(advance_loop_command in release_text, "release evidence packet missing operator advance-loop smoke", failures)
    require(advance_loop_command in ci_text, "CI workflow missing operator advance-loop smoke", failures)
    loop_control_command = "python3 scripts/operator_loop_control_smoke.py"
    require(loop_control_command in release_text, "release evidence packet missing operator loop-control smoke", failures)
    require(loop_control_command in ci_text, "CI workflow missing operator loop-control smoke", failures)
    launch_packet_command = "python3 scripts/operator_loop_launch_packet_smoke.py"
    require(launch_packet_command in release_text, "release evidence packet missing operator loop-launch-packet smoke", failures)
    require(launch_packet_command in ci_text, "CI workflow missing operator loop-launch-packet smoke", failures)
    runtime_doctor_command = "python3 scripts/operator_runtime_doctor_smoke.py"
    require(runtime_doctor_command in release_text, "release evidence packet missing operator runtime-doctor smoke", failures)
    require(runtime_doctor_command in ci_text, "CI workflow missing operator runtime-doctor smoke", failures)
    start_check_api_command = "python3 scripts/operator_start_check_api_smoke.py"
    require(start_check_api_command in release_text, "release evidence packet missing operator start-check API smoke", failures)
    require(start_check_api_command in ci_text, "CI workflow missing operator start-check API smoke", failures)
    start_check_cli_markers = ["python3 scripts/operator_start_check_smoke.py", "--adapter hermes", "--adapter openclaw"]
    require(has_all(release_text, start_check_cli_markers), "release evidence packet missing operator start-check CLI/API smoke", failures)
    require(has_all(ci_text, start_check_cli_markers), "CI workflow missing operator start-check CLI/API smoke", failures)
    live_readiness_command = "python3 scripts/v1_5_live_product_readiness_smoke.py --require-adapter hermes --require-adapter openclaw"
    require(live_readiness_command in release_text, "release evidence packet missing live product-readiness proof command", failures)
    require(live_readiness_command not in ci_text, "live product-readiness proof must remain manual-live and out of CI", failures)
    current_code_command = "python3 scripts/v1_5_current_code_product_evidence.py --base-url http://127.0.0.1:<current-code-port> --db-path /tmp/<current-code-agentops>.db --confirm-live"
    require(current_code_command in release_text, "release evidence packet missing current-code product evidence command", failures)
    require(current_code_command not in ci_text, "current-code live product evidence must remain manual-live and out of CI", failures)

    output = json.dumps({"operation": "historical_v1_5_component_coverage", "ok": not failures, "candidate_state": "NOT_RELEASED", "evidence_class": "historical_static_ci_matrix", "product_readiness_proof": False, "release_authority": False, "items": items, "failures": failures, "safety": {"read_only": True, "ledger_mutated": False, "live_execution_performed": False, "token_omitted": True}}, ensure_ascii=False, indent=2)
    require(not any(pattern.search(output) for pattern in SECRET_PATTERNS), "evidence output leaked token-like material", failures)
    if failures:
        output = json.dumps({"operation": "historical_v1_5_component_coverage", "ok": False, "candidate_state": "NOT_RELEASED", "evidence_class": "historical_static_ci_matrix", "product_readiness_proof": False, "release_authority": False, "items": items, "failures": failures, "safety": {"read_only": True, "ledger_mutated": False, "live_execution_performed": False, "token_omitted": True}}, ensure_ascii=False, indent=2)
    print(output)
    return 0 if not failures else 1


if __name__ == "__main__":
    raise SystemExit(main())
