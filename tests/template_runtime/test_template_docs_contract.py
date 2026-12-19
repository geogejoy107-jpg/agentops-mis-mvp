from __future__ import annotations

import argparse
import re
import sqlite3
import unittest
from pathlib import Path

from agentops_mis_cli.agentops import build_parser
from template_runtime.career_http import dispatch_career_http
from template_runtime.launch_template_http import (
    dispatch_unavailable_launch_template,
)
from template_runtime.quant_http import dispatch_quant_http
from template_runtime.research_operations_mount import (
    build_research_read_handlers,
    build_research_write_handlers,
)
from templates.research_lab.operations import WRITE_OPERATIONS


ROOT = Path(__file__).resolve().parents[2]
STATE_MARKER = "Current candidate state: **NOT_RELEASED**; `canonical=false`."
HISTORICAL_1BA = "1ba58e558a78bde24f00e768bc7c89fead226070"
HISTORICAL_7DF = "7df8400f696f58a5ee8dc99b803e78da18f6fac0"
COMPLETE_STATE_RE = re.compile(
    r"(?im)^\s*(?:[-*]\s*)?(?:"
    r"Current candidate state:\s*[`*]*COMPLETE[`*]*(?:;.*)?"
    r"|FINAL_STATE:\s*[`*]*COMPLETE[`*]*"
    r")\s*[.;]?\s*$"
)

PLATFORM_SECTIONS = {
    "docs/templates/platform/CURRENT_STATE_AND_HANDOFF_V1.md": (
        "## Current candidate truth",
        (HISTORICAL_1BA, HISTORICAL_7DF),
    ),
    "docs/templates/platform/EVIDENCE_INDEX_V1.md": (
        "## Current candidate evidence",
        (HISTORICAL_1BA, HISTORICAL_7DF),
    ),
    "docs/templates/platform/DEFECT_LEDGER_V1.md": (
        "## Current candidate blockers",
        (HISTORICAL_1BA, HISTORICAL_7DF),
    ),
    "docs/templates/platform/SECURITY_REVIEW_V1.md": (
        "## Current candidate security posture",
        (HISTORICAL_1BA,),
    ),
}

DOMAIN_DOCS = (
    "docs/templates/career_sim/API_CLI.md",
    "docs/templates/quant_research/API_CLI_UI.md",
    "docs/templates/quant_research/RELEASE_NOTES.md",
    "docs/templates/research_lab/API_CLI_UI.md",
    "docs/templates/research_lab/FINAL_PACK_GAP_MATRIX.md",
    "docs/templates/research_lab/EXTERNAL_ACCEPTANCE.md",
    "docs/templates/research_lab/C0_INTEGRATION_CHANGE_REQUEST.md",
)

RESEARCH_CAPABILITY_DOCS = (
    "docs/templates/research_lab/API_CLI_UI.md",
    "docs/templates/research_lab/FINAL_PACK_GAP_MATRIX.md",
    "docs/templates/research_lab/EXTERNAL_ACCEPTANCE.md",
    "docs/templates/research_lab/C0_INTEGRATION_CHANGE_REQUEST.md",
)

SUPERSEDED_MVP_DOCS = (
    "docs/PRODUCT_DECISIONS.md",
    "docs/IMPLEMENTATION_PLAN.md",
    "docs/ARCHITECTURE.md",
    "docs/RISK_REGISTER.md",
    "docs/CODEX_NEXTJS_HANDOFF_PROMPT.md",
    "docs/PRODUCT_UNDERSTANDING.md",
    "docs/TECHNICAL_SOLUTION.md",
    "docs/TEST_PLAN.md",
    "docs/SANDBOX_VS_CODEX.md",
    "docs/SYSTEM_PLANNING_ANALYSIS_DESIGN.md",
    "docs/CHINESE_PRESENTATION_SCRIPT.md",
    "docs/PRESENTATION_BRIEF.md",
    "docs/P0_CODEX_EXECUTION_BACKLOG.md",
    "docs/P0_OPEN_SOURCE_RESEARCH_AND_DELIVERY_PLAN.md",
    "docs/V1_2_1_DEMO_RELEASE_SPEC.md",
    "docs/DEMO_CHECKLIST.md",
    "docs/DEMO_CHECKLIST_V1_2.md",
    "outputs/CAPABILITY_ROADMAP.md",
    "outputs/OUTPUT_SUMMARY.md",
)

CURRENT_HANDOFFS = (
    "docs/templates/research_lab/DOMAIN_LINE_FINAL_HANDOFF.yaml",
    "docs/templates/research_lab/DOMAIN_LINE_HANDOFF.yaml",
    "docs/templates/career_sim/DOMAIN_LINE_FINAL_HANDOFF.yaml",
    "docs/templates/quant_research/DOMAIN_LINE_HANDOFF.yaml",
    "docs/templates/platform/PLATFORM_CONTRACT_HANDOFF_FINAL.yaml",
)

CURRENT_PLATFORM_TRUTH_DOCS = (
    "docs/templates/platform/CURRENT_STATE_AND_HANDOFF_V1.md",
    "docs/templates/platform/EVIDENCE_INDEX_V1.md",
    "docs/templates/platform/SECURITY_REVIEW_V1.md",
    "docs/templates/platform/EXACT_RELEASE_ACCEPTANCE_MATRIX_V1.md",
    "docs/templates/platform/RELEASE_CHECKLIST_V1.md",
    "docs/templates/platform/EXTERNAL_RESOURCE_GATES.md",
    "docs/templates/platform/RELEASE_NOTES_V1.md",
)

HISTORICAL_PROJECT_DOCS = (
    "docs/project/PROJECT_STATE.md",
    "docs/project/BACKLOG.md",
    "docs/project/HANDOFF.md",
    "docs/project/CURRENT_CONTEXT_SNAPSHOT.md",
    "docs/NOTION_OPEN_SOURCE_LOOP_CONVERGENCE_PLAN.md",
)

HISTORICAL_RESEARCH_DOCS = (
    "docs/research/OPEN_SOURCE_BASE_INDEX_V1_1.md",
    "docs/research/OSBI_V1_1_FINAL_PLAN.md",
    "docs/research/OSBI_V1_1_HANDOFF.md",
    "docs/research/evidence/OSBI_V1_1_EVIDENCE_COMPENDIUM.md",
)

HISTORICAL_POINTER_COMPLETION_DOCS = (
    "docs/PRODUCT_DECISIONS.md",
    "docs/TEST_PLAN.md",
    "docs/PRODUCT_UNDERSTANDING.md",
    "docs/research/OSBI_V1_1_HANDOFF.md",
    "docs/DEMO_CHECKLIST_V1_2.md",
    "docs/research/OSBI_V1_1_FINAL_PLAN.md",
    "docs/CHINESE_PRESENTATION_SCRIPT.md",
    "docs/research/OPEN_SOURCE_BASE_INDEX_V1_1.md",
    "docs/PRESENTATION_BRIEF.md",
    "docs/research/evidence/OSBI_V1_1_EVIDENCE_COMPENDIUM.md",
    "docs/RISK_REGISTER.md",
    "docs/ARCHITECTURE.md",
    "docs/P0_CODEX_EXECUTION_BACKLOG.md",
    "docs/DEMO_CHECKLIST.md",
    "docs/P0_OPEN_SOURCE_RESEARCH_AND_DELIVERY_PLAN.md",
    "docs/TECHNICAL_SOLUTION.md",
    "docs/IMPLEMENTATION_PLAN.md",
    "docs/V1_2_1_DEMO_RELEASE_SPEC.md",
    "docs/SYSTEM_PLANNING_ANALYSIS_DESIGN.md",
    "docs/SANDBOX_VS_CODEX.md",
    "docs/CODEX_NEXTJS_HANDOFF_PROMPT.md",
    "docs/OPERATING_RULES.md",
)

SUPERSEDED_EXECUTION_DOCS = (
    "docs/V1_5_EIGHT_PRODUCT_CLOSURE_SPEC.md",
    "docs/V1_5_AGENT_GATEWAY_HARDENING_OBJECTIVE.md",
    "docs/PARALLEL_PRODUCT_DELIVERY_BRANCH_PLAN.md",
    "docs/INTEGRATION_COMMANDER_RUNBOOK.md",
)

HISTORICAL_UI_RESEARCH_DOCS = (
    "docs/design/AGENTOPS_MIS_UI_UX_SPEC_V2.md",
    "docs/design/UI_BENCHMARK_RESEARCH_2026.md",
    "docs/design/GEMINI_UI_IMPLEMENTATION_HANDOFF.md",
    "docs/design/PIXEL_OFFICE_TEMPLATE_FOUNDATION.md",
)

HISTORICAL_COMPONENT_RELEASE_DOCS = {
    "docs/templates/career_sim/RELEASE_NOTES_1.0.0.md": (
        "HISTORICAL_COMPONENT_CANDIDATE",
        "CUR-C2-001",
    ),
    "docs/templates/research_lab/RELEASE_NOTES.md": (
        "HISTORICAL_COMPONENT_CANDIDATE",
        "CUR-C1-001",
    ),
    "docs/design/SPATIAL_OS_FOUNDATION_V0.md": (
        "SUPERSEDED_DESIGN_HISTORY",
        "Historical proposed next slice — not executable",
    ),
}

HISTORICAL_DATED_WORK_DOCS = (
    "docs/V1_5_BRANCH_AUDIT_AND_MERGE_PLAN.md",
    "docs/LOOP_WORK_PACKET_DECISION_ACCEPTANCE.md",
    "docs/project/EVALUATION_SCORECARD_HANDOFF.md",
    "docs/project/PIXEL_OFFICE_TEMPLATE_HANDOFF.md",
    "docs/project/SPATIAL_OS_FOUNDATION_HANDOFF.md",
    "docs/agent_plans/2026-06-22-evaluation-scorecard-v0.md",
    "docs/agent_plans/2026-06-22-pixel-office-template-foundation.md",
    "docs/agent_plans/2026-06-23-spatial-os-foundation-v0.md",
)

HISTORICAL_PRIVATE_HOST_CORE_DOCS = {
    "docs/PRIVATE_HOST_DOCTOR_ACTIONS_ACCEPTANCE.md": (
        "HISTORICAL_PRIVATE_HOST_DOCTOR_EVIDENCE"
    ),
    "docs/PRIVATE_HOST_PREVIEW42_CANDIDATE_2026_07_23.md": (
        "HISTORICAL_PRIVATE_HOST_PREVIEW42_EVIDENCE"
    ),
    "docs/PRIVATE_HOST_CODEX_BRIDGE_INTEGRATION_ACCEPTANCE.md": (
        "HISTORICAL_PRIVATE_HOST_CODEX_BRIDGE_EVIDENCE"
    ),
    "docs/PRIVATE_HOST_PREVIEW39_CANDIDATE_2026_07_22.md": (
        "HISTORICAL_PRIVATE_HOST_PREVIEW39_EVIDENCE"
    ),
}

HISTORICAL_PRIVATE_HOST_COMPONENT_DOCS = (
    "docs/PRIVATE_HOST_RELAY_OWNER_CONTROL_ACCEPTANCE.md",
    "docs/LOCAL_L4_RELAY_TRANSPORT_ACCEPTANCE.md",
)

HISTORICAL_POINT_IN_TIME_COMPONENT_DOCS = (
    "docs/AGENT_TASK_HARNESS_RESEARCH_CONSTRAINTS_ACCEPTANCE.md",
    "docs/HARNESS_STYLE_AGENTOPS_OPERATING_ACCEPTANCE.md",
    "docs/HTTP_LOOP_WORK_PACKET_ACCEPTANCE.md",
    "docs/LOCAL_HARNESS_PROOF_READBACK_ACCEPTANCE.md",
    "docs/LOCAL_HARNESS_PROOF_GOVERNED_LAUNCH_ACCEPTANCE.md",
    "docs/LOCAL_HARNESS_PROOF_RECEIPT_READBACK_STATUS_ACCEPTANCE.md",
    "docs/LOOP_DRIVER_DECISION_GATE_ACCEPTANCE.md",
    "docs/LOOP_DRIVER_DOGFOOD_ACCEPTANCE.md",
    "docs/COMMERCIAL_CONFIG_BOUNDARY_ACCEPTANCE.md",
    "docs/COMMERCIAL_CONFIG_STATUS_ACCEPTANCE.md",
    "docs/COMMERCIAL_CONFIG_OPERATOR_ACTION_UI_ACCEPTANCE.md",
    "docs/COMMERCIAL_RECEIPT_PLAN_ACCEPTANCE.md",
    "docs/COMMERCIAL_RECEIPT_RECORDING_ACCEPTANCE.md",
    "docs/COMMERCIAL_RECEIPT_PREPARED_ACTION_BINDING_ACCEPTANCE.md",
    "docs/COMMERCIAL_PREPARED_ACTION_EXECUTION_RECEIPT_ACCEPTANCE.md",
    "docs/COMMERCIAL_RERUN_BUNDLE_PREVIEW_ACCEPTANCE.md",
    "docs/PRODUCTION_UI_HOST_FOUNDATION_ACCEPTANCE.md",
    "docs/HUMAN_BROWSER_AUTH_FOUNDATION_ACCEPTANCE.md",
    "docs/PRIVATE_HOST_BUNDLE_ACCEPTANCE.md",
    "docs/PRIVATE_HOST_LIFECYCLE_ACCEPTANCE.md",
    "docs/PRIVATE_HOST_BACKGROUND_SERVICE_ACCEPTANCE.md",
    "docs/PRIVATE_HOST_MACOS_LAUNCHER_ACCEPTANCE.md",
    "docs/PRIVATE_HOST_MANAGED_RESTART_ACCEPTANCE.md",
    "docs/PRIVATE_HOST_RESTART_RECOVERY_ACCEPTANCE.md",
    "docs/OPEN_SOURCE_ADOPTION_PACKET_ACCEPTANCE.md",
    "docs/PIXEL_OPERATING_MAP_ACCEPTANCE.md",
    "docs/UI_V2_ADOPTION_PACKET_ACCEPTANCE.md",
    "docs/STAR_OFFICE_UI_ADOPTION_PACKET_ACCEPTANCE.md",
    "docs/SPATIAL_RESEARCH_ART_ADOPTION_PACKET_ACCEPTANCE.md",
    "docs/SPATIAL_RESEARCH_SEMANTIC_CONTRACT_ACCEPTANCE.md",
    "docs/SPATIAL_ZONE_AUTHORITY_READBACK_ACCEPTANCE.md",
)

CURRENT_AUTHORITY_POINTERS = (
    "docs/templates/platform/EXACT_RELEASE_ACCEPTANCE_MATRIX_V1.md",
    "docs/templates/platform/DEFECT_LEDGER_V1.md",
    "docs/templates/platform/DECISIONS_AND_BACKLOG_V1.md",
)


def read(relative: str) -> str:
    return (ROOT / relative).read_text(encoding="utf-8")


def section_between(text: str, start: str, end: str) -> str:
    lines = text.splitlines()
    start_indexes = [index for index, line in enumerate(lines) if line == start]
    end_indexes = [index for index, line in enumerate(lines) if line == end]
    if len(start_indexes) != 1 or len(end_indexes) != 1:
        raise AssertionError(
            "section headings must each occur exactly once: "
            f"{start!r}={len(start_indexes)} / {end!r}={len(end_indexes)}"
        )
    start_index = start_indexes[0]
    end_index = end_indexes[0]
    if start_index >= end_index:
        raise AssertionError(
            f"section headings are out of order: {start!r} / {end!r}"
        )
    return "\n".join(lines[start_index + 1 : end_index])


def document_preamble(text: str) -> str:
    lines = text.splitlines()
    first_section = next(
        (index for index, line in enumerate(lines) if line.startswith("## ")),
        len(lines),
    )
    return "\n".join(lines[:first_section])


def section_after(text: str, heading: str) -> str:
    lines = text.splitlines()
    indexes = [index for index, line in enumerate(lines) if line == heading]
    if len(indexes) != 1:
        raise AssertionError(
            f"section heading must occur exactly once: {heading!r}={len(indexes)}"
        )
    return "\n".join(lines[indexes[0] + 1 :])


def subparser_choices(parser: argparse.ArgumentParser) -> dict[str, argparse.ArgumentParser]:
    action = next(
        (
            item
            for item in parser._actions
            if isinstance(item, argparse._SubParsersAction)
        ),
        None,
    )
    if action is None:
        raise AssertionError(f"parser has no subcommands: {parser.prog}")
    return action.choices


class TemplateDocumentationContractTests(unittest.TestCase):
    def test_historical_component_notes_cannot_override_current_authority(self) -> None:
        for relative, required_markers in HISTORICAL_COMPONENT_RELEASE_DOCS.items():
            with self.subTest(relative=relative):
                text = read(relative)
                preamble = document_preamble(text)
                self.assertIn("NOT_RELEASED", preamble)
                for authority in CURRENT_AUTHORITY_POINTERS:
                    self.assertIn(authority, preamble)
                for marker in required_markers:
                    self.assertIn(marker, text)

        research = read("docs/templates/research_lab/RELEASE_NOTES.md")
        self.assertIn("configuration-dependent", research)
        self.assertIn("mounts only `budgets/evaluate`", research)
        self.assertNotIn("`runtime/resume` is now mounted", research)
        self.assertNotIn("`runtime/dispatch` is now also mounted", research)

        career = read("docs/templates/career_sim/RELEASE_NOTES_1.0.0.md")
        self.assertIn("internal P0 prerequisites", career)
        self.assertIn("CAREER_LINE_COMPLETE=false", career)

    def test_point_in_time_component_slices_cannot_select_current_priority(
        self,
    ) -> None:
        stale_priority_heading = re.compile(
            r"(?im)^#{1,4}\s+(?:Next\b|Current Preview\b|"
            r"Open Before Release\b|Remaining (?:External Gate|Release Gates)\b)"
        )
        for relative in HISTORICAL_POINT_IN_TIME_COMPONENT_DOCS:
            with self.subTest(point_in_time_component=relative):
                body = read(relative)
                preamble = document_preamble(body)
                self.assertRegex(
                    preamble,
                    r"HISTORICAL_[A-Z0-9_]+_COMPONENT_EVIDENCE",
                )
                self.assertIn(STATE_MARKER, preamble)
                self.assertIn("release_authority=false", preamble)
                self.assertIn("Historical provenance only", preamble)
                self.assertNotRegex(preamble, r"(?m)^FINAL_STATE\s*:")
                for pointer in CURRENT_AUTHORITY_POINTERS:
                    self.assertIn(pointer, preamble)
                self.assertNotRegex(body, stale_priority_heading)

    def test_historical_pointer_completion_docs_bind_current_authority(
        self,
    ) -> None:
        historical_marker = re.compile(
            r"(?:HISTORICAL_[A-Z0-9_]+|SUPERSEDED_[A-Z0-9_]+)"
        )
        stale_priority_heading = re.compile(
            r"(?im)^#{1,4}\s+(?:Next\b|Current Preview\b|"
            r"Open Before Release\b|Remaining (?:External Gate|Release Gates)\b)"
        )
        for relative in HISTORICAL_POINTER_COMPLETION_DOCS:
            with self.subTest(historical_pointer_completion=relative):
                body = read(relative)
                preamble = document_preamble(body)
                self.assertRegex(preamble, historical_marker)
                for pointer in CURRENT_AUTHORITY_POINTERS:
                    self.assertIn(pointer, preamble)
                self.assertNotRegex(body, stale_priority_heading)

        handoff = read("docs/research/OSBI_V1_1_HANDOFF.md")
        self.assertIn(
            "## Historical next single action — not executable",
            handoff,
        )
        self.assertIn("At that frozen snapshot", handoff)

    def test_all_scoped_docs_are_not_released_candidates(self) -> None:
        for relative in (*PLATFORM_SECTIONS, *DOMAIN_DOCS):
            with self.subTest(relative=relative):
                text = read(relative)
                preamble = document_preamble(text)
                state_lines = [
                    line
                    for line in preamble.splitlines()
                    if line.startswith("Current candidate state:")
                ]
                self.assertEqual(
                    state_lines,
                    [STATE_MARKER],
                    f"{relative} must declare exactly one current state in its preamble",
                )
                final_state_lines = [
                    line
                    for line in preamble.splitlines()
                    if line.startswith("FINAL_STATE:")
                ]
                self.assertEqual(final_state_lines, [])
                if relative in PLATFORM_SECTIONS:
                    current_heading = PLATFORM_SECTIONS[relative][0]
                    current_scope = section_between(
                        text,
                        current_heading,
                        "## Retained historical exact-object evidence",
                    )
                else:
                    current_scope = text
                self.assertNotRegex(current_scope, COMPLETE_STATE_RE)

    def test_current_and_historical_sections_do_not_cross_contaminate(self) -> None:
        history_heading = "## Retained historical exact-object evidence"
        for relative, (current_heading, required_history) in PLATFORM_SECTIONS.items():
            with self.subTest(relative=relative):
                text = read(relative)
                current = section_between(text, current_heading, history_heading)
                history = section_after(text, history_heading)
                self.assertNotIn(HISTORICAL_1BA, current)
                self.assertNotIn(HISTORICAL_7DF, current)
                for exact_object in required_history:
                    self.assertIn(exact_object, history)

    def test_shared_cli_parser_matches_documented_mounts(self) -> None:
        top = subparser_choices(build_parser())
        template = subparser_choices(top["template"])
        self.assertNotIn("career", template)
        self.assertNotIn("quant-research", template)
        self.assertIn("research-lab", template)
        self.assertEqual(
            set(subparser_choices(template["research-lab"])),
            {"read", "execute"},
        )

        career = read("docs/templates/career_sim/API_CLI.md")
        quant = read("docs/templates/quant_research/API_CLI_UI.md")
        research = read("docs/templates/research_lab/API_CLI_UI.md")
        self.assertIn("Shared CLI mount: `NOT_MOUNTED`.", career)
        self.assertIn("Shared CLI mount: `NOT_MOUNTED`.", quant)
        self.assertIn("Shared CLI mount: `MOUNTED`", research)
        self.assertIn("exactly `read` and `execute`", research)
        self.assertIn(
            "Standalone domain parser: `NOT_SHIPPED_AS_AGENTOPS_SUBCOMMAND`.",
            research,
        )

    def test_career_quant_shared_posts_remain_fail_closed(self) -> None:
        auth = {
            "mode": "human_session",
            "workspace_id": "ws_docs_contract",
            "account_id": "usr_docs_contract",
            "role": "operator",
        }
        conn = sqlite3.connect(":memory:")
        try:
            career = dispatch_career_http(
                conn,
                method="POST",
                path="/api/v1/templates/career_sim/episodes",
                query={},
                auth_context=auth,
                career_database_path=Path("/not-used-by-post.sqlite3"),
            )
            quant = dispatch_quant_http(
                conn,
                method="POST",
                path="/api/v1/templates/quant_research/actions/backtest",
                query={},
                auth_context=auth,
            )
        finally:
            conn.close()
        self.assertIsNone(career)
        self.assertIsNone(quant)

        for path in (
            "/api/v1/templates/career_sim/episodes",
            "/api/v1/templates/quant_research/actions/backtest",
        ):
            with self.subTest(path=path):
                fallback = dispatch_unavailable_launch_template(
                    method="POST",
                    path=path,
                    auth_context=auth,
                )
                self.assertIsNotNone(fallback)
                status, payload = fallback
                self.assertEqual(status, 503)
                self.assertEqual(
                    payload["error_code"],
                    "template.production_core_ports_unavailable",
                )
                self.assertFalse(payload["canonical"])
                self.assertTrue(payload["false_success_omitted"])

    def test_research_mount_inventory_is_configuration_dependent(self) -> None:
        self.assertEqual(len(WRITE_OPERATIONS), 15)
        self.assertEqual(
            set(build_research_write_handlers()),
            {"budgets/evaluate"},
        )
        conn = sqlite3.connect(":memory:")
        try:
            reads = build_research_read_handlers(
                conn,
                runtime_health=lambda: {"status": "unavailable"},
                receipt_verifier=object(),
            )
        finally:
            conn.close()
        self.assertIn("attempts/logs", reads)

        for relative in RESEARCH_CAPABILITY_DOCS:
            with self.subTest(relative=relative):
                text = read(relative)
                self.assertRegex(
                    text,
                    re.compile(
                        r"Advanced write mount:\s*`CONFIGURATION_DEPENDENT`"
                    ),
                )
                self.assertIn("mounted_write_operations", text)
                self.assertIn("Attempt-log read mount: `MOUNTED`.", text)

    def test_quant_release_separates_internal_and_external_gates(self) -> None:
        text = read("docs/templates/quant_research/RELEASE_NOTES.md")
        internal = section_between(
            text,
            "## Open internal gates",
            "## External acceptance gates",
        )
        external = section_after(text, "## External acceptance gates")
        normalized_internal = " ".join(internal.split())
        normalized_external = " ".join(external.split())
        self.assertIn(
            "Shared product-mount gate classification: `INTERNAL`.",
            normalized_internal,
        )
        self.assertIn("shared POST", normalized_internal)
        self.assertIn("shared CLI", normalized_internal)
        self.assertIn("P0", normalized_internal)
        self.assertIn("1af116dc", normalized_internal)
        self.assertIn("plan_198ba4586b02bdbe", normalized_internal)
        self.assertIn("external verifier", normalized_internal)
        self.assertIn("malformed nested JSON", normalized_internal)
        self.assertIn(
            "Official-resource and governed-release gate classification: "
            "`EXTERNAL_AFTER_INTERNAL_CLOSURE`.",
            normalized_external,
        )
        self.assertIn(
            "internal P0/P1/P2 findings and exact gates close",
            normalized_external,
        )

    def test_research_gap_keeps_internal_deadline_rejection(self) -> None:
        gap = read("docs/templates/research_lab/FINAL_PACK_GAP_MATRIX.md")
        acceptance = read("docs/templates/research_lab/EXTERNAL_ACCEPTANCE.md")
        for relative, text in (
            ("FINAL_PACK_GAP_MATRIX.md", gap),
            ("EXTERNAL_ACCEPTANCE.md", acceptance),
        ):
            with self.subTest(relative=relative):
                normalized = " ".join(text.split())
                self.assertIn("1caf25539", normalized)
                self.assertIn("plan_3a3561b8ccc3188a", normalized)
                self.assertIn("SQLite deadline", normalized)
                self.assertIn("Crossref timeout misclassification", normalized)
                self.assertIn("fixed OpenSSL subprocess timeouts", normalized)
        self.assertIn("`INTERNAL_REMEDIATION_REQUIRED`", gap)
        self.assertIn("one absolute deadline", gap)

    def test_security_review_describes_subprocess_boundary_truthfully(self) -> None:
        security = read("docs/templates/platform/SECURITY_REVIEW_V1.md")
        current = section_between(
            security,
            "## Current candidate security posture",
            "## Retained historical exact-object evidence",
        )
        normalized = " ".join(current.split())
        self.assertIn(
            "No shell invocation or caller-controlled executable/package URI "
            "is accepted.",
            normalized,
        )
        self.assertIn(
            "Template Runtime does use fixed-argv OpenSSL subprocesses and "
            "bounded operator-owned key/trust paths; these remain reviewed "
            "attack surfaces.",
            normalized,
        )

    def test_current_evidence_keeps_jiuwenswarm_design_only(self) -> None:
        evidence = read("docs/templates/platform/EVIDENCE_INDEX_V1.md")
        current = section_between(
            evidence,
            "## Current candidate evidence",
            "## Retained historical exact-object evidence",
        )
        for token in (
            "release_0.2.3",
            "048945398cc10d10626f6593085c33413af5421e",
            "b0bb02b030e66a5a12c492ff5a06e91c0f9e207d49dce93bcc174a76916c3430",
            "IMPLEMENTATION_ABSENT",
            "Remote CI execution: `NOT_RUN`",
        ):
            self.assertIn(token, current)
        self.assertIn("cb5ba9edc43b6efa67d1fb543227db017a09c191", current)
        self.assertIn("workflow definition", current)
        self.assertNotIn("Remote CI execution: `PASS`", current)
        self.assertNotIn("Remote CI execution: `SUCCESS`", current)
        normalized = " ".join(current.split())
        self.assertNotRegex(
            normalized,
            re.compile(
                r"(?i)\bremote CI (?:execution )?(?:has )?"
                r"(?:passed|succeeded|is green)\b"
            ),
        )
        self.assertNotRegex(
            normalized,
            re.compile(
                r"(?i)\bJiuwen(?:Swarm)?(?: v2)?"
                r"(?: (?:implementation|runtime))? (?:is )?"
                r"(?:complete|available|mounted|implemented)\b"
            ),
        )

    def test_current_handoffs_bind_to_live_blockers_and_mount_truth(self) -> None:
        authority = (
            "docs/templates/platform/EXACT_RELEASE_ACCEPTANCE_MATRIX_V1.md"
        )

        research = read(
            "docs/templates/research_lab/DOMAIN_LINE_FINAL_HANDOFF.yaml"
        )
        for token in (
            "current_candidate_state: NOT_RELEASED",
            f"current_truth_authority: {authority}",
            "CUR-C1-001",
            "1caf25539...",
            "plan_3a3561b8ccc3188a",
            "CUR-C0-001",
            "CUR-JS-001",
            "CUR-PKG-001",
            "CUR-REL-001",
            "CONFIGURATION_DEPENDENT",
            "only budgets/evaluate is mounted",
            "mounted_write_operations is authoritative",
        ):
            self.assertIn(token, research)
        self.assertIn(
            "open_defects:\n  p0: []\n  p1:\n    - id: CUR-C1-001",
            research,
        )
        self.assertNotIn(
            "14 advanced write handlers are mounted by default",
            research,
        )

        career = read(
            "docs/templates/career_sim/DOMAIN_LINE_FINAL_HANDOFF.yaml"
        )
        for token in (
            "current_candidate_state: NOT_RELEASED",
            f"current_truth_authority: {authority}",
            "CUR-C2-001",
            "one canonical domain-intent hash",
            "side effects bound to C0 resume",
            "native C0 graph",
            "templates:write",
        ):
            self.assertIn(token, career)
        self.assertIn(
            "open_defects:\n  p0:\n    - id: CUR-C2-001",
            career,
        )

        quant = read(
            "docs/templates/quant_research/DOMAIN_LINE_HANDOFF.yaml"
        )
        for token in (
            "current_candidate_state: NOT_RELEASED",
            f"current_truth_authority: {authority}",
            "CUR-C2-001",
            "plan_4c41846f689ae9b5",
            "CUR-C3-001",
            "1af116dc...",
            "plan_198ba4586b02bdbe",
        ):
            self.assertIn(token, quant)
        self.assertIn(
            "open_defects:\n  p0:\n    - id: CUR-C2-001",
            quant,
        )
        self.assertIn(
            "  p1:\n    - id: CUR-C3-001",
            quant,
        )

        platform = read(
            "docs/templates/platform/PLATFORM_CONTRACT_HANDOFF_FINAL.yaml"
        )
        for token in (
            "handoff_scope: FROZEN_CONTRACT_HISTORY_ONLY",
            f"current_truth_authority: {authority}",
            "current_candidate_state: NOT_RELEASED",
            "open_blockers_scope: HISTORICAL_EXTERNAL_BOUNDARIES_ONLY",
            "CUR-C0-001",
            "CUR-C1-001",
            "CUR-C2-001",
            "CUR-C3-001",
            "CUR-JS-001",
            "CUR-PKG-001",
            "CUR-REL-001",
            "ATTEMPT_LOGS_MOUNTED_WRITES_CONFIGURATION_DEPENDENT",
        ):
            self.assertIn(token, platform)
        self.assertIn(
            "current_internal_blockers:\n"
            "  - CUR-C0-001\n"
            "  - CUR-C1-001\n"
            "  - CUR-C2-001\n"
            "  - CUR-C3-001\n"
            "  - CUR-JS-001\n"
            "  - CUR-PKG-001\n"
            "  - CUR-REL-001",
            platform,
        )
        self.assertNotIn("ATTEMPT_LOGS_AND_14_ADVANCED_WRITES_OPEN", platform)

        for relative in CURRENT_HANDOFFS:
            with self.subTest(final_state_relative=relative):
                self.assertNotRegex(
                    read(relative),
                    r"(?m)^FINAL_STATE\s*:",
                    "interim/current handoffs must not use the reserved "
                    "FINAL_STATE field",
                )

        ledger = read("docs/templates/platform/DEFECT_LEDGER_V1.md")
        self.assertIn("| CUR-C3-001 | P1 |", ledger)
        for token in (
            "tsk_final_exact_head_local_matrix_20260824",
            "plan_e11cc58c29f60b08",
            "run_gw_4a19cb3ff19e",
            "1,366 tests",
            "1,243-component SBOM",
            "LOCAL_EXACT_HEAD_MATRIX_PASS",
            "remote CI/deploy/readback `NOT_RUN`",
        ):
            self.assertIn(token, ledger)

    def test_old_research_handoff_is_only_a_superseded_pointer(self) -> None:
        old = read("docs/templates/research_lab/DOMAIN_LINE_HANDOFF.yaml")
        self.assertIn("LINE_STATE: SUPERSEDED", old)
        self.assertIn("handoff_status: SUPERSEDED", old)
        self.assertIn("current_candidate_state: NOT_RELEASED", old)
        self.assertIn(
            "superseded_by: "
            "docs/templates/research_lab/DOMAIN_LINE_FINAL_HANDOFF.yaml",
            old,
        )
        self.assertIn("canonical: false", old)
        top_level_keys = [
            line.split(":", 1)[0]
            for line in old.splitlines()
            if line and not line[0].isspace() and ":" in line
        ]
        self.assertEqual(
            top_level_keys,
            [
                "line",
                "LINE_COMPLETE",
                "LINE_STATE",
                "handoff_status",
                "superseded_by",
                "current_candidate_state",
                "current_truth_authority",
                "note",
                "canonical",
            ],
        )
        for legacy_key in (
            "FINAL_STATE",
            "candidate_commit",
            "tests",
            "open_defects",
            "remaining_work",
            "change_requests",
        ):
            self.assertNotIn(f"{legacy_key}:", old)

    def test_platform_truth_docs_bind_b1_without_admitting_successor(self) -> None:
        exact_b1 = "b1e82d5edf79a2fe000d6ff1b3e8731fdf8c26d2"
        for relative in CURRENT_PLATFORM_TRUTH_DOCS:
            with self.subTest(relative=relative):
                current = read(relative)
                self.assertIn(exact_b1, current)
                self.assertIn("NOT_RELEASED", current)
                self.assertIn("successor", current.lower())
                self.assertNotIn("2179f5ba3498242a383b4ec639951f53ee2487b6", current)
                self.assertNotIn("FINAL_EXACT_HEAD_RERUN_PENDING", current)
                self.assertNotRegex(current, r"(?i)\b1,?326 tests\b")

        evidence = read("docs/templates/platform/EVIDENCE_INDEX_V1.md")
        for token in (
            "683 tests/two skips per interpreter",
            "1366/four skips total",
            "Vite transformed 2295 modules",
            "added 285 packages and audited 286",
            "1188 tracked files/zero secret findings",
            "Private Host clean-consumer/lifecycle and full-bundle gates passed",
            "CycloneDX 1.5, 1243 components",
            "46e3df76a88b0a8916de1ce6abecb17903894aece7ce76a5e0398778c3b1851f",
            "Remote CI execution: `NOT_RUN`",
        ):
            self.assertIn(token, evidence)

        matrix = read(
            "docs/templates/platform/EXACT_RELEASE_ACCEPTANCE_MATRIX_V1.md"
        )
        self.assertIn("PASS_LOCAL_EXACT_OBJECT", matrix)
        self.assertIn("DOCUMENTATION_SUCCESSOR_VALIDATION_PENDING", matrix)
        self.assertIn("Frontend lint/type closure", matrix)
        self.assertIn("| Branch protection/remote CI |", matrix)
        self.assertIn("| NOT_RUN |", matrix)

    def test_old_mvp_instructions_are_unambiguously_superseded(self) -> None:
        marker = "Status: **SUPERSEDED_MVP_HISTORY**."
        for relative in SUPERSEDED_MVP_DOCS:
            with self.subTest(relative=relative):
                preamble = document_preamble(read(relative))
                self.assertIn(marker, preamble)
                self.assertIn(
                    "retained for provenance only",
                    preamble,
                )
                self.assertIn(
                    "docs/templates/platform/EXACT_RELEASE_ACCEPTANCE_MATRIX_V1.md",
                    preamble,
                )
                self.assertIn(
                    "docs/templates/platform/DEFECT_LEDGER_V1.md",
                    preamble,
                )
                self.assertIn(
                    "docs/templates/platform/DECISIONS_AND_BACKLOG_V1.md",
                    preamble,
                )

        readme = read("README.md")
        self.assertIn("## 当前实现基线", readme)
        self.assertIn("当前候选状态是 **NOT_RELEASED**", readme)
        self.assertIn("SUPERSEDED_MVP_HISTORY", readme)
        self.assertNotIn("本沙盒环境无法稳定安装 npm 依赖", readme)
        self.assertNotIn(
            "本地 Codex 应把这个参考实现迁移成 Next.js",
            readme,
        )
        for relative in (
            "PRODUCT_UNDERSTANDING.md",
            "TECHNICAL_SOLUTION.md",
            "TEST_PLAN.md",
            "SANDBOX_VS_CODEX.md",
        ):
            self.assertRegex(
                readme,
                rf"{re.escape(relative)}[^\n]*SUPERSEDED",
            )
        for relative in (
            "PRESENTATION_BRIEF.md",
            "CHINESE_PRESENTATION_SCRIPT.md",
            "SYSTEM_PLANNING_ANALYSIS_DESIGN.md",
            "DEMO_CHECKLIST.md",
            "CAPABILITY_ROADMAP.md",
            "OUTPUT_SUMMARY.md",
        ):
            matching_lines = [
                line for line in readme.splitlines() if relative in line
            ]
            self.assertTrue(matching_lines, relative)
            self.assertTrue(
                any("历史 MVP" in line for line in matching_lines),
                matching_lines,
            )

        backlog = read("docs/P0_CODEX_EXECUTION_BACKLOG.md")
        self.assertIn("docs/templates/platform/ARCHITECTURE_V1.md", backlog)
        self.assertIn(
            "docs/templates/platform/EXACT_RELEASE_ACCEPTANCE_MATRIX_V1.md",
            backlog,
        )
        self.assertNotIn(
            "`docs/TECHNICAL_SOLUTION.md`、`docs/RISK_REGISTER.md`、本任务书",
            backlog,
        )

        historical_experiment_section = readme.split(
            "## 历史 V1 OpenClaw 实验脚本", 1
        )[1].split("## 历史交付与汇报材料", 1)[0]
        self.assertIn("不构成当前", historical_experiment_section)
        self.assertIn("已验证计划", historical_experiment_section)
        self.assertIn("适用批准", historical_experiment_section)

        experiment_report = document_preamble(
            read("outputs/V1_OPENCLAW_EXPERIMENT.md")
        )
        self.assertIn("HISTORICAL_EXPERIMENT_EVIDENCE", experiment_report)
        self.assertIn(
            "not current, governed, or release evidence",
            experiment_report,
        )
        for pointer in CURRENT_AUTHORITY_POINTERS:
            self.assertIn(pointer, experiment_report)
        experiment_script = read("scripts/openclaw_v1_experiment.py")
        self.assertIn("tombstone_receipt", experiment_script)
        self.assertIn("HISTORICAL_EXPERIMENT_EVIDENCE", experiment_script)
        for forbidden in (
            "import sqlite3",
            "DB_PATH",
            "OPENCLAW_HOME",
            "Path.home",
            "write_text",
            "insert_experiment",
            "subprocess",
        ):
            with self.subTest(forbidden_legacy_experiment_code=forbidden):
                self.assertNotIn(forbidden, experiment_script)

    def test_active_authority_consumers_cannot_revive_historical_state(self) -> None:
        exact = "docs/templates/platform/EXACT_RELEASE_ACCEPTANCE_MATRIX_V1.md"
        defects = "docs/templates/platform/DEFECT_LEDGER_V1.md"
        decisions = "docs/templates/platform/DECISIONS_AND_BACKLOG_V1.md"

        for relative in SUPERSEDED_EXECUTION_DOCS:
            with self.subTest(superseded_execution_doc=relative):
                preamble = document_preamble(read(relative))
                self.assertIn("SUPERSEDED_PROJECT_HISTORY", preamble)
                self.assertIn("NOT_RELEASED", preamble)
                self.assertIn(exact, preamble)
                self.assertIn(defects, preamble)
                self.assertIn(decisions, preamble)

        operating_rules = document_preamble(read("docs/OPERATING_RULES.md"))
        self.assertIn("SUPERSEDED_MVP_HISTORY", operating_rules)
        self.assertIn("NOT_RELEASED", operating_rules)

        for relative in HISTORICAL_UI_RESEARCH_DOCS:
            with self.subTest(historical_ui_reference=relative):
                preamble = document_preamble(read(relative))
                self.assertIn("HISTORICAL_UI_RESEARCH_EVIDENCE", preamble)
                self.assertIn("NOT_RELEASED", preamble)
                self.assertIn(exact, preamble)
                self.assertIn(defects, preamble)
                self.assertIn(decisions, preamble)

        ui_handoff = read("docs/design/GEMINI_UI_IMPLEMENTATION_HANDOFF.md")
        self.assertNotIn("codex/agent-gateway-kb-demo", ui_handoff)
        self.assertNotIn("design/gemini-ui-research-spec-v2", ui_handoff)

        current_decisions = read(decisions)
        self.assertIn("component-history inputs only", current_decisions)
        self.assertIn("Pre-release publish authorization", current_decisions)
        self.assertIn("post-release final acceptance", current_decisions)
        self.assertIn("must never be pre-forged", current_decisions)
        current_handoff = read(
            "docs/templates/platform/CURRENT_STATE_AND_HANDOFF_V1.md"
        )
        self.assertIn("pre-release authorization receipt", current_handoff)
        self.assertIn("final release receipt", current_handoff)
        self.assertIn("never pre-forged", current_handoff)
        current_release_checklist = read(
            "docs/templates/platform/RELEASE_CHECKLIST_V1.md"
        )
        self.assertIn(
            "Never use a post-release final receipt",
            current_release_checklist,
        )

        for relative in HISTORICAL_DATED_WORK_DOCS:
            with self.subTest(historical_dated_work=relative):
                preamble = document_preamble(read(relative))
                self.assertRegex(
                    preamble,
                    r"HISTORICAL_(?:PROJECT|AGENT_PLAN)_EVIDENCE|SUPERSEDED_PROJECT_HISTORY",
                )
                self.assertIn("NOT_RELEASED", preamble)
                self.assertIn(exact, preamble)
                self.assertIn(defects, preamble)
                self.assertIn(decisions, preamble)

        evaluation_baseline = document_preamble(
            read("docs/evaluation/EVALUATION_BASELINE_2026-06-22.md")
        )
        self.assertIn("HISTORICAL_EVALUATION_EVIDENCE", evaluation_baseline)
        self.assertIn("NOT_RELEASED", evaluation_baseline)
        self.assertIn(exact, evaluation_baseline)
        self.assertIn(defects, evaluation_baseline)
        self.assertIn(decisions, evaluation_baseline)
        evaluation_scorecard = document_preamble(
            read("docs/evaluation/EVALUATION_SCORECARD_V0.md")
        )
        self.assertIn("COMPONENT_EVALUATION_SPEC", evaluation_scorecard)
        self.assertIn("release_authority=false", evaluation_scorecard)
        self.assertIn("NOT_RELEASED", evaluation_scorecard)

        research_ci = read(".github/workflows/research-lab-incubator.yml")
        self.assertNotIn("codex/research-lab-ssh-mainline", research_ci)
        self.assertNotIn("codex/osbi-v1-1-mainline", research_ci)
        self.assertRegex(research_ci, r"(?m)^  push:\n    paths:\n")

        for relative in HISTORICAL_PROJECT_DOCS:
            with self.subTest(relative=relative):
                body = read(relative)
                preamble = document_preamble(body)
                self.assertIn("Status: **SUPERSEDED_PROJECT_HISTORY**.", preamble)
                self.assertIn("NOT_RELEASED", preamble)
                self.assertIn(exact, preamble)
                self.assertIn(defects, preamble)
                self.assertIn(decisions, preamble)
                self.assertNotRegex(
                    body,
                    r"(?im)^## (?:Next(?: Single)? Action|Next(?: Safe)? Slice|Current Priority)\s*$",
                )

        historical_snapshot = read("docs/project/CURRENT_CONTEXT_SNAPSHOT.md")
        self.assertIn(
            "## Historical proposed next action — not executable",
            historical_snapshot,
        )
        self.assertIn("historical_status: ActiveDevelopment", historical_snapshot)
        self.assertIn("historical_priority: P0", historical_snapshot)
        self.assertIn("historical_next_action:", historical_snapshot)
        self.assertNotIn("\nstatus: ActiveDevelopment", historical_snapshot)
        self.assertNotIn("\npriority: P0", historical_snapshot)
        self.assertNotIn("\nnext_action:", historical_snapshot)

        decision_history = document_preamble(read("docs/project/DECISIONS.md"))
        self.assertIn("HISTORICAL_PROJECT_GOVERNANCE", decision_history)
        self.assertIn(exact, decision_history)
        self.assertIn(defects, decision_history)
        self.assertIn(decisions, decision_history)

        for relative in (
            "AGENTS.md",
            "AGENT_WORKFLOW.md",
            ".agents/skills/project-ledger/SKILL.md",
            "PROJECT_SPEC.md",
            "docs/project/README.md",
            "docs/project/CHATGPT_PROJECT_INSTRUCTIONS.md",
            "docs/project/PROJECT_OPERATING_RULES.md",
        ):
            with self.subTest(active_consumer=relative):
                body = read(relative)
                self.assertIn(exact, body)
                self.assertIn(defects, body)
                self.assertIn(decisions, body)

        self.assertNotIn(
            "1. `docs/project/PROJECT_STATE.md`\n2. `docs/project/DECISIONS.md`",
            read("AGENTS.md"),
        )
        self.assertNotIn(
            "1. Read `docs/project/PROJECT_STATE.md`.",
            read("AGENT_WORKFLOW.md"),
        )

        checklist_preamble = document_preamble(
            read("docs/V1_5_MERGE_READINESS_CHECKLIST.md")
        )
        self.assertIn("Current candidate state: **NOT_RELEASED**", checklist_preamble)
        self.assertIn("legacy v1.5 declared-state inputs only", checklist_preamble)
        self.assertIn(exact, checklist_preamble)
        claims = read("docs/PUBLIC_CLAIMS_AND_LIMITATIONS.md")
        self.assertIn("Current candidate state is **NOT_RELEASED**", claims)
        self.assertIn(exact, claims)
        self.assertIn(defects, claims)
        public_gate = read("scripts/public_claims_release_gate_smoke.py")
        self.assertIn(
            "current candidate NOT_RELEASED under the platform exact release authority",
            public_gate,
        )
        self.assertNotIn(
            "NOT_READY until exact RC evidence advances it, then READY_TO_MERGE",
            public_gate,
        )

        for relative in HISTORICAL_RESEARCH_DOCS:
            with self.subTest(research_history=relative):
                preamble = document_preamble(read(relative))
                self.assertIn("HISTORICAL_RESEARCH_EVIDENCE", preamble)
                self.assertIn(exact, preamble)
                self.assertIn("not current product", preamble)

        project_memory = document_preamble(
            read("docs/PROJECT_MEMORY_CURRENT_STATE.md")
        )
        self.assertIn(STATE_MARKER, project_memory)
        self.assertIn("cumulative historical memory record", project_memory)
        for pointer in CURRENT_AUTHORITY_POINTERS:
            self.assertIn(pointer, project_memory)
        self.assertIn("git rev-parse HEAD", project_memory)
        self.assertNotIn("8f2fa73ab72821ed7fe7c062f9e04dd84af05c20", project_memory)

    def test_private_host_history_cannot_select_current_release_priority(self) -> None:
        for relative, classification in HISTORICAL_PRIVATE_HOST_CORE_DOCS.items():
            with self.subTest(private_host_history=relative):
                body = read(relative)
                preamble = document_preamble(body)
                normalized = " ".join(body.split())
                self.assertIn(classification, preamble)
                self.assertIn(STATE_MARKER, preamble)
                self.assertIn("release_authority=false", preamble)
                self.assertIn("Historical provenance only", preamble)
                for pointer in CURRENT_AUTHORITY_POINTERS:
                    self.assertIn(pointer, preamble)
                self.assertNotIn("## Next Safe Slice", body)
                self.assertNotIn("## Next Slice", body)
                self.assertNotIn("The latest installed receipt", body)
                self.assertNotIn("The next promotion gate is", body)
                self.assertNotIn("Promotion still requires", body)
                self.assertNotRegex(
                    normalized,
                    re.compile(
                        r"(?i)\bcurrently installed\b.{0,160}"
                        r"\bremains the authority\b"
                    ),
                )

        doctor = read("docs/PRIVATE_HOST_DOCTOR_ACTIONS_ACCEPTANCE.md")
        self.assertIn(
            "historical open gates, not current instructions",
            doctor,
        )
        preview42 = read(
            "docs/PRIVATE_HOST_PREVIEW42_CANDIDATE_2026_07_23.md"
        )
        self.assertIn("On 2026-07-23", preview42)
        self.assertIn("as an open gate", preview42)
        bridge = read(
            "docs/PRIVATE_HOST_CODEX_BRIDGE_INTEGRATION_ACCEPTANCE.md"
        )
        self.assertIn("## Open gates recorded on 2026-07-29", bridge)
        preview39 = read(
            "docs/PRIVATE_HOST_PREVIEW39_CANDIDATE_2026_07_22.md"
        )
        self.assertIn("## Open gate recorded on 2026-07-22", preview39)

        for relative in HISTORICAL_PRIVATE_HOST_COMPONENT_DOCS:
            with self.subTest(private_host_component_history=relative):
                body = read(relative)
                preamble = document_preamble(body)
                normalized = " ".join(body.split())
                self.assertIn(
                    "HISTORICAL_PRIVATE_HOST_RELAY_COMPONENT_EVIDENCE",
                    preamble,
                )
                self.assertIn(STATE_MARKER, preamble)
                self.assertIn("release_authority=false", preamble)
                self.assertIn("deployment_authorized=false", preamble)
                for pointer in CURRENT_AUTHORITY_POINTERS:
                    self.assertIn(pointer, preamble)
                self.assertIn(
                    "## Historical unapproved deployment provenance",
                    body,
                )
                self.assertIn(
                    "No deployment approval or present priority is conveyed here",
                    normalized,
                )
                self.assertNotIn("## Next Slice", body)


if __name__ == "__main__":
    unittest.main()
