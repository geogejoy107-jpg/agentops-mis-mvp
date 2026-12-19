#!/usr/bin/env python3
"""Verify public release claims match tested local-MVP behavior."""
from __future__ import annotations

import json
import re
from pathlib import Path


ROOT = Path(__file__).resolve().parents[1]
CLAIMS_DOC = ROOT / "docs" / "PUBLIC_CLAIMS_AND_LIMITATIONS.md"
FILES = {
    "claims": CLAIMS_DOC,
    "checklist": ROOT / "docs" / "V1_5_MERGE_READINESS_CHECKLIST.md",
    "project_spec": ROOT / "PROJECT_SPEC.md",
    "readme": ROOT / "README.md",
    "demo_script": ROOT / "docs" / "DEMO_VIDEO_SCRIPT.md",
    "presentation": ROOT / "docs" / "PRESENTATION_BRIEF.md",
    "release_provenance": ROOT / "docs" / "RELEASE_PROVENANCE.md",
    "third_party_notices": ROOT / "docs" / "THIRD_PARTY_NOTICES.md",
    "project_memory_state": ROOT / "docs" / "PROJECT_MEMORY_CURRENT_STATE.md",
    "product_decisions_history": ROOT / "docs" / "PRODUCT_DECISIONS.md",
    "implementation_plan_history": ROOT / "docs" / "IMPLEMENTATION_PLAN.md",
    "architecture_history": ROOT / "docs" / "ARCHITECTURE.md",
    "risk_register_history": ROOT / "docs" / "RISK_REGISTER.md",
    "nextjs_prompt_history": ROOT / "docs" / "CODEX_NEXTJS_HANDOFF_PROMPT.md",
    "product_understanding_history": ROOT / "docs" / "PRODUCT_UNDERSTANDING.md",
    "technical_solution_history": ROOT / "docs" / "TECHNICAL_SOLUTION.md",
    "test_plan_history": ROOT / "docs" / "TEST_PLAN.md",
    "sandbox_vs_codex_history": ROOT / "docs" / "SANDBOX_VS_CODEX.md",
    "system_planning_history": ROOT / "docs" / "SYSTEM_PLANNING_ANALYSIS_DESIGN.md",
    "chinese_presentation_history": ROOT / "docs" / "CHINESE_PRESENTATION_SCRIPT.md",
    "p0_backlog_history": ROOT / "docs" / "P0_CODEX_EXECUTION_BACKLOG.md",
    "p0_research_plan_history": ROOT / "docs" / "P0_OPEN_SOURCE_RESEARCH_AND_DELIVERY_PLAN.md",
    "v121_release_spec_history": ROOT / "docs" / "V1_2_1_DEMO_RELEASE_SPEC.md",
    "demo_checklist_history": ROOT / "docs" / "DEMO_CHECKLIST.md",
    "demo_checklist_v121_history": ROOT / "docs" / "DEMO_CHECKLIST_V1_2.md",
    "capability_roadmap_history": ROOT / "outputs" / "CAPABILITY_ROADMAP.md",
    "output_summary_history": ROOT / "outputs" / "OUTPUT_SUMMARY.md",
}

SUPERSEDED_MVP_LABELS = (
    "presentation",
    "product_decisions_history",
    "implementation_plan_history",
    "architecture_history",
    "risk_register_history",
    "nextjs_prompt_history",
    "product_understanding_history",
    "technical_solution_history",
    "test_plan_history",
    "sandbox_vs_codex_history",
    "system_planning_history",
    "chinese_presentation_history",
    "p0_backlog_history",
    "p0_research_plan_history",
    "v121_release_spec_history",
    "demo_checklist_history",
    "demo_checklist_v121_history",
    "capability_roadmap_history",
    "output_summary_history",
)
SECRET_PATTERNS = [
    re.compile(r"Authorization:", re.IGNORECASE),
    re.compile(r"Bearer\s+[A-Za-z0-9._~+/=-]+"),
    re.compile(r"agtok_[A-Za-z0-9_]+"),
    re.compile(r"agtsess_[A-Za-z0-9_]+"),
    re.compile(r"sk-[A-Za-z0-9]{20,}"),
    re.compile(r"ntn_[A-Za-z0-9]{8,}"),
]
DISALLOWED_UNQUALIFIED_CLAIMS = [
    "hosted SaaS is ready",
    "production-ready multi-tenant",
    "commercially ready",
    "commercial ready",
    "billing is live",
    "Dify live sync is available",
    "Notion bidirectional sync is available",
    "generic approval resumes tool actions",
    "Star-Office art is commercial-ready",
    "stores raw prompts",
    "stores raw model responses",
    "stores credentials",
]


def read(path: Path) -> str:
    return path.read_text(encoding="utf-8")


def require(condition: bool, message: str, failures: list[str]) -> None:
    if not condition:
        failures.append(message)


def contains_any(text: str, needles: list[str]) -> bool:
    lowered = text.lower()
    return any(needle.lower() in lowered for needle in needles)


def has_phrase(text: str, phrase: str) -> bool:
    return " ".join(phrase.lower().split()) in " ".join(text.lower().split())


def preamble_before_first_section(text: str) -> str:
    lines = text.splitlines()
    first_section = next(
        (index for index, line in enumerate(lines) if line.startswith("## ")),
        len(lines),
    )
    return "\n".join(lines[:first_section])


def main() -> int:
    failures: list[str] = []
    docs: dict[str, str] = {}
    for label, path in FILES.items():
        require(path.exists(), f"missing public-claims evidence file: {path.relative_to(ROOT)}", failures)
        docs[label] = read(path) if path.exists() else ""

    claims = docs.get("claims", "")
    required_claim_doc_phrases = [
        "local-first AI workforce/MIS control plane",
        "Current candidate state is **NOT_RELEASED**",
        "docs/templates/platform/EXACT_RELEASE_ACCEPTANCE_MATRIX_V1.md",
        "Historical `NOT_READY` and `READY_TO_MERGE` vocabulary",
        "Hosted SaaS, billing, production multi-tenant fleet management, marketplace",
        "Hermes/OpenClaw live execution is protected/manual",
        "Dify, Notion and other external connectors are adapter or prepared-action paths",
        "Star-Office-UI and other pixel-office references are reference-only",
        "does not store raw credentials, private prompts, raw model responses",
        "Do not claim",
    ]
    for phrase in required_claim_doc_phrases:
        require(has_phrase(claims, phrase), f"public claims doc missing phrase: {phrase}", failures)

    checklist = docs.get("checklist", "")
    require(
        "- [x] Known limitations and public-claims checklist." in checklist
        and "scripts/public_claims_release_gate_smoke.py" in checklist,
        "merge readiness checklist does not close public-claims gate with this smoke",
        failures,
    )
    checklist_preamble = preamble_before_first_section(checklist)
    require(
        "Current candidate state: **NOT_RELEASED**" in checklist_preamble,
        "legacy v1.5 checklist does not defer current state to NOT_RELEASED",
        failures,
    )
    require(
        "docs/templates/platform/EXACT_RELEASE_ACCEPTANCE_MATRIX_V1.md"
        in checklist_preamble,
        "legacy v1.5 checklist lacks current release-truth authority",
        failures,
    )
    require(
        "legacy v1.5 declared-state inputs only" in checklist_preamble,
        "legacy v1.5 machine fields are not scoped as historical declarations",
        failures,
    )
    require(
        "Current status: `READY_TO_MERGE`" in checklist
        and "Current state:\n\n```text\nREADY_TO_MERGE\n```" in checklist,
        "legacy v1.5 parser fields changed unexpectedly",
        failures,
    )

    project_spec = docs.get("project_spec", "")
    require("MIS must not store raw secrets" in project_spec, "PROJECT_SPEC missing no-raw-storage boundary", failures)
    require("exact tool-action resume" in project_spec and "prepared-action context" in project_spec, "PROJECT_SPEC missing approval semantics qualifier", failures)
    require("The current candidate state is **NOT_RELEASED**" in project_spec, "PROJECT_SPEC missing current NOT_RELEASED authority", failures)
    require("docs/templates/platform/DEFECT_LEDGER_V1.md" in project_spec, "PROJECT_SPEC missing current defect authority", failures)

    readme = docs.get("readme", "")
    require("默认不调用外部 API" in readme, "README missing default no-external-API qualifier", failures)
    require("不提交 `agentops_mis.db`、credentials、真实 prompts、私聊正文或完整 transcripts" in readme, "README missing repo hygiene claim boundary", failures)
    require("当前候选状态是 **NOT_RELEASED**" in readme, "README missing current NOT_RELEASED qualifier", failures)
    require("SUPERSEDED_MVP_HISTORY" in readme, "README does not mark the old Next.js prompt superseded", failures)
    require("本沙盒环境无法稳定安装 npm 依赖" not in readme, "README still publishes the obsolete npm/sandbox claim", failures)
    require("本地 Codex 应把这个参考实现迁移成 Next.js" not in readme, "README still publishes the obsolete Next.js rewrite instruction", failures)
    for label in SUPERSEDED_MVP_LABELS:
        preamble = preamble_before_first_section(docs.get(label, ""))
        require(
            "Status: **SUPERSEDED_MVP_HISTORY**." in preamble,
            f"{label} is not marked as superseded MVP history before its first section",
            failures,
        )
        require(
            "retained for provenance only" in preamble,
            f"{label} is missing the provenance-only boundary",
            failures,
        )
        require(
            "docs/templates/platform/EXACT_RELEASE_ACCEPTANCE_MATRIX_V1.md"
            in preamble,
            f"{label} is missing the current release-truth pointer",
            failures,
        )
        require(
            "docs/templates/platform/DECISIONS_AND_BACKLOG_V1.md" in preamble,
            f"{label} is missing the current decisions pointer",
            failures,
        )

    demo_script = docs.get("demo_script", "")
    require("Do not claim Dify live sync or Notion bidirectional sync" in demo_script, "demo script missing connector claim limit", failures)
    require("Do not claim hosted SaaS, billing or production multi-tenant fleet management" in demo_script, "demo script missing hosted/billing/fleet claim limit", failures)
    require("local MVP for classroom demonstration" in demo_script, "demo script missing local MVP qualifier", failures)

    presentation = docs.get("presentation", "")
    require("Commercial direction:" in presentation and "Future marketplace" in presentation, "presentation must frame commercial material as future direction", failures)

    release_provenance = docs.get("release_provenance", "")
    third_party = docs.get("third_party_notices", "")
    require("commercial-build exclusions" in release_provenance, "release provenance missing commercial exclusion framing", failures)
    require("commercial/public distribution is blocked" in release_provenance.lower(), "release provenance missing commercial/public block", failures)
    require("legal advice" in third_party and "final legal review" in third_party, "third-party notices missing legal-review qualifier", failures)

    project_memory = docs.get("project_memory_state", "")
    require("Still do not claim hosted/commercial readiness" in project_memory, "project memory state missing hosted/commercial readiness limit", failures)
    project_memory_preamble = preamble_before_first_section(project_memory)
    require("Current candidate state: **NOT_RELEASED**; `canonical=false`." in project_memory_preamble, "project memory preamble missing NOT_RELEASED/canonical=false", failures)
    require("cumulative historical memory record" in project_memory_preamble, "project memory does not identify itself as cumulative history", failures)
    require("docs/templates/platform/EXACT_RELEASE_ACCEPTANCE_MATRIX_V1.md" in project_memory_preamble, "project memory missing current release-truth authority", failures)
    require("git rev-parse HEAD" in project_memory_preamble, "project memory missing runtime-derived exact-head rule", failures)
    require("8f2fa73ab72821ed7fe7c062f9e04dd84af05c20" not in project_memory_preamble, "project memory preamble still exposes the historical SHA as current", failures)

    public_bundle = "\n".join(docs.values())
    for phrase in DISALLOWED_UNQUALIFIED_CLAIMS:
        require(phrase.lower() not in public_bundle.lower(), f"found disallowed unqualified claim: {phrase}", failures)

    secret_hits = [pattern.pattern for pattern in SECRET_PATTERNS if pattern.search(public_bundle)]
    require(not secret_hits, f"public-claims evidence leaked token-like material: {secret_hits}", failures)

    output = {
        "ok": not failures,
        "operation": "public_claims_release_gate",
        "documents": [str(path.relative_to(ROOT)) for path in FILES.values()],
        "allowed_claims": [
            "local-first AI workforce/MIS control plane",
            "current candidate NOT_RELEASED under the platform exact release authority",
            "legacy v1.5 NOT_READY/READY_TO_MERGE states cannot advance current release truth",
            "protected/manual live Hermes/OpenClaw evidence only",
        ],
        "disallowed_unqualified_claims_checked": len(DISALLOWED_UNQUALIFIED_CLAIMS),
        "safety": {
            "read_only": True,
            "ledger_mutated": False,
            "live_execution_performed": False,
            "token_omitted": True,
        },
        "failures": failures,
    }
    print(json.dumps(output, ensure_ascii=False, indent=2, sort_keys=True))
    return 1 if failures else 0


if __name__ == "__main__":
    raise SystemExit(main())
