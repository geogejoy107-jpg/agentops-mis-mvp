from __future__ import annotations

import unittest
import json
import subprocess
import sys

from templates.research_lab.budgets import BudgetGate, ResearchBudget
from templates.research_lab.contracts import ResearchError, canonical_hash
from templates.research_lab.exports import (
    bdci_evaluation_script,
    bdci_submission_package,
    build_verified_bdci_submission_package,
    manuscript_section,
    reproducibility_bundle,
    research_receipt,
)
from .support import TEST_TRUST, signed


class ExportsBudgetsTests(unittest.TestCase):
    @staticmethod
    def _claim(claim_id="clm_1", evaluation_id="eval_1"):
        return {
            "research_claim_id": claim_id,
            "status": "supported",
            "evidence": [{
                "claim_evidence_id": f"cev_{evaluation_id}",
                "job_attempt_id": f"att_{evaluation_id}",
                "seed": 7,
                "role": "candidate",
                "evaluation_id": evaluation_id,
                "metric_artifact_id": f"art_metric_{evaluation_id}",
                "figure_table_artifact_id": f"art_figure_{evaluation_id}",
                "reviewer_id": f"usr_{evaluation_id}",
            }],
        }

    @staticmethod
    def _repro(claims):
        normalized = sorted(
            claims, key=lambda item: item["research_claim_id"],
        )
        value = {
            "claim_evidence_bindings": normalized,
            "evaluation_ids": sorted(
                binding["evaluation_id"]
                for claim in normalized for binding in claim["evidence"]
            ),
            "reviewer_ids": sorted({
                binding["reviewer_id"]
                for claim in normalized for binding in claim["evidence"]
            }),
            "contains_raw_prompts_or_secrets": False,
        }
        return {**value, "bundle_hash": canonical_hash(value)}

    class EvidencePort:
        def verify_submission_evidence(self, *, references):
            return signed({"verified":True, "claim_ids":list(references["claim_ids"]), "reference_hash":canonical_hash({"submission_kind": "bdci_2026", "references": {key: list(value) for key, value in sorted(references.items())}})}, "research.bdci-submission-evidence/v1")
        def verify_export_evidence(self, *, export_kind, references): return signed({"verified":True, "export_kind":export_kind, "reference_hash":canonical_hash({"export_kind": export_kind, "references": {key: list(map(str, value)) for key, value in sorted(references.items())}})}, "research.export-evidence/v1")
    def test_budget_gate_blocks_overage_and_requires_approval(self) -> None:
        budget = ResearchBudget(10, 1000, 50, 2, 1, 300, 2, 10)
        result = BudgetGate.evaluate(budget=budget, consumed={"gpu_hours": 9, "tokens": 100}, request={"gpu_hours": 2, "tokens": 10, "cost_usd": 12}, stage="pilot")
        self.assertFalse(result["allowed"])
        self.assertTrue(result["approval_required"])

    def test_reproducibility_bundle_and_receipt_bind_core_evidence(self) -> None:
        protocol = {"protocol_hash": "a" * 64, "code_commit": "b" * 40, "dataset_version": "d1", "environment_lock_hash": "c" * 64, "seeds": [7, 11]}
        bundle = reproducibility_bundle(protocol=protocol, attempts=[{"job_attempt_id": "att_1"}], metrics=[{"metric_snapshot_id": "met_1"}], artifacts=[{"artifact_id": "art_1", "sha256": "d" * 64, "media_type": "application/json"}], claims=[{"research_claim_id": "clm_1", "evaluation_id": "eval_1", "reviewer_id": "usr_1"}], evidence_port=self.EvidencePort(), trust=TEST_TRUST)
        self.assertFalse(bundle["contains_raw_prompts_or_secrets"])
        receipt = research_receipt(core_refs={"workspace_id": "ws_1", "project_id": "prj_1", "task_id": "tsk_tpl_v1_research_20260810", "plan_id": "plan_1", "run_id": "run_1", "audit_id": "aud_1"}, protocol_hash="a" * 64, experiment_id="exp_1", trial_ids=["trl_1"], attempt_ids=["att_1"], artifact_ids=["art_1"], evaluation_ids=["eval_1"], claim_ids=["clm_1"], reviewer_ids=["usr_1"], external_integrations=[{"name": "ssh_gpu", "status": "unavailable"}], evidence_port=self.EvidencePort(), trust=TEST_TRUST)
        self.assertFalse(receipt["canonical"])

    def test_reproducibility_readback_binds_protocol_metrics_artifacts_evaluations_and_reviewers(self) -> None:
        class RecordingPort(self.EvidencePort):
            def __init__(self): self.references = None
            def verify_export_evidence(self, *, export_kind, references):
                self.references = references
                return super().verify_export_evidence(export_kind=export_kind, references=references)
        port = RecordingPort()
        reproducibility_bundle(protocol={"protocol_hash": "a" * 64, "code_commit": "b" * 40, "dataset_version": "d1", "environment_lock_hash": "c" * 64, "seeds": [7]}, attempts=[{"job_attempt_id": "att_1"}], metrics=[{"metric_snapshot_id": "met_1"}], artifacts=[{"artifact_id": "art_1", "sha256": "d" * 64}], claims=[{"research_claim_id": "clm_1", "evaluation_id": "eval_1", "reviewer_id": "usr_1"}], evidence_port=port, trust=TEST_TRUST)
        self.assertTrue({"protocol_hashes", "metric_ids", "artifact_sha256s", "evaluation_ids", "reviewer_ids"}.issubset(port.references))
        class ForgedPort:
            def verify_export_evidence(self, *, export_kind, references): return {"verified": True, "export_kind": export_kind, "reference_hash": canonical_hash({"export_kind": export_kind, "references": {key: list(map(str, value)) for key, value in sorted(references.items())}}), "receipt_hash": "0" * 64}
        with self.assertRaisesRegex(ResearchError, "verification|readback|envelope"):
            reproducibility_bundle(protocol={"protocol_hash": "a" * 64, "code_commit": "b" * 40, "dataset_version": "d1", "environment_lock_hash": "c" * 64, "seeds": [7]}, attempts=[], metrics=[], artifacts=[], claims=[], evidence_port=ForgedPort(), trust=TEST_TRUST)

    def test_evidence_sections_require_claims_and_citation_locators(self) -> None:
        with self.assertRaisesRegex(ResearchError, "claim references"):
            manuscript_section(section="results", content_artifact_id="art_text", claim_ids=[], figure_artifact_ids=[], table_artifact_ids=[], citations=[], evidence_port=self.EvidencePort(), trust=TEST_TRUST)
        with self.assertRaisesRegex(ResearchError, "source and locator"):
            manuscript_section(section="method", content_artifact_id="art_text", claim_ids=["clm_1"], figure_artifact_ids=[], table_artifact_ids=[], citations=[{"literature_id": "lit_1", "locator": ""}], evidence_port=self.EvidencePort(), trust=TEST_TRUST)

    def test_bdci_evaluation_and_submission_are_materialized_and_checksums_bound(self) -> None:
        evaluation = bdci_evaluation_script(input_schema={"prediction": "number"}, output_schema={"score": "number"}, metric="accuracy")
        claims = [self._claim()]
        repro = self._repro(claims)
        package = bdci_submission_package(short_paper="# Results", iclr_export="\\section{Results}", reproducibility=repro, input_output_manifest={"input_schema": {"prediction": "number"}, "output_schema": {"score": "number"}}, evaluation_script=evaluation, claims=claims, evidence_port=self.EvidencePort(), trust=TEST_TRUST)
        self.assertIn("evaluation/evaluate.py", package["files"])
        self.assertEqual(len(package["manifest"]["entries"]), 6)
        self.assertEqual(len(package["package_hash"]), 64)
        with self.assertRaisesRegex(ResearchError, "without passed"):
            bdci_submission_package(short_paper="x", iclr_export="y", reproducibility=repro, input_output_manifest={"input_schema": {"x": 1}, "output_schema": {"y": 1}}, evaluation_script=evaluation, claims=[{"status": "weak"}], evidence_port=self.EvidencePort(), trust=TEST_TRUST)
        invalid = subprocess.run((sys.executable, "-c", evaluation), input=json.dumps({"garbage": True}), text=True, capture_output=True)
        self.assertNotEqual(invalid.returncode, 0)
        valid = subprocess.run((sys.executable, "-c", evaluation), input=json.dumps({"input": {"prediction": 1.0}, "output": {"score": 1.0}, "predictions": [1, 0], "targets": [1, 1]}), text=True, capture_output=True)
        self.assertEqual(json.loads(valid.stdout)["score"], 0.5)

    def test_bdci_builder_is_deterministic_bounded_and_path_exact(self) -> None:
        schema = {
            "input_schema": {"feature": "number"},
            "output_schema": {"label": "integer"},
        }
        evaluation = bdci_evaluation_script(
            input_schema=schema["input_schema"],
            output_schema=schema["output_schema"],
            metric="accuracy",
        )
        arguments = {
            "short_paper": "# Evidence-bound result",
            "iclr_export": "\\section{Evidence-bound result}",
            "reproducibility": self._repro([self._claim("clm_2", "eval_2"), self._claim()]),
            "input_output_manifest": schema,
            "evaluation_script": evaluation,
            "claims": [self._claim("clm_2", "eval_2"), self._claim()],
            "core_readback_receipt_hash": "b" * 64,
        }
        first = build_verified_bdci_submission_package(**arguments)
        second = build_verified_bdci_submission_package(**arguments)
        self.assertEqual(first, second)
        paths = tuple(first["files"])
        self.assertEqual(paths, tuple(sorted(paths)))
        self.assertEqual(paths, tuple(item["path"] for item in first["manifest"]["entries"]))
        self.assertEqual(len(paths), len(set(paths)))
        self.assertEqual(len(paths), 6)
        self.assertLessEqual(first["manifest"]["total_size_bytes"], 4 * 1024 * 1024)
        self.assertEqual(
            first["manifest"]["total_size_bytes"],
            sum(len(value.encode("utf-8")) for value in first["files"].values()),
        )
        self.assertEqual(
            [item["research_claim_id"] for item in json.loads(first["files"]["submission/claims.json"])],
            ["clm_1", "clm_2"],
        )
        for entry in first["manifest"]["entries"]:
            content = first["files"][entry["path"]].encode("utf-8")
            self.assertEqual(entry["size_bytes"], len(content))
            self.assertEqual(entry["sha256"], __import__("hashlib").sha256(content).hexdigest())

    def test_bdci_claims_preserve_complete_multiseed_evidence_bindings(self) -> None:
        evaluation = bdci_evaluation_script(
            input_schema={"feature": "number"},
            output_schema={"label": "integer"},
            metric="accuracy",
        )
        claim = self._claim()
        claim["evidence"] = []
        for role in ("baseline", "candidate"):
            for seed in (7, 11):
                suffix = f"{role}_{seed}"
                claim["evidence"].append({
                    "claim_evidence_id": f"cev_{suffix}",
                    "job_attempt_id": f"att_{suffix}",
                    "seed": seed,
                    "role": role,
                    "evaluation_id": f"eval_{suffix}",
                    "metric_artifact_id": f"art_metric_{suffix}",
                    "figure_table_artifact_id": f"art_figure_{suffix}",
                    "reviewer_id": f"usr_{suffix}",
                })
        package = build_verified_bdci_submission_package(
            short_paper="paper",
            iclr_export="tex",
            reproducibility=self._repro([claim]),
            input_output_manifest={
                "input_schema": {"feature": "number"},
                "output_schema": {"label": "integer"},
            },
            evaluation_script=evaluation,
            claims=[claim],
            core_readback_receipt_hash="b" * 64,
        )
        observed = json.loads(package["files"]["submission/claims.json"])[0]
        self.assertEqual(len(observed["evidence"]), 4)
        self.assertEqual(
            [(item["role"], item["seed"]) for item in observed["evidence"]],
            [("baseline", 7), ("baseline", 11), ("candidate", 7), ("candidate", 11)],
        )
        self.assertEqual(
            {item["evaluation_id"] for item in observed["evidence"]},
            {f"eval_{role}_{seed}" for role in ("baseline", "candidate") for seed in (7, 11)},
        )

    def test_bdci_schema_metric_and_script_are_strict(self) -> None:
        with self.assertRaisesRegex(ResearchError, "accuracy"):
            bdci_evaluation_script(
                input_schema={"feature": "number"},
                output_schema={"label": "integer"},
                metric="f1",
            )
        for input_schema, output_schema in (
            ({}, {"label": "integer"}),
            ({"bad key": "number"}, {"label": "integer"}),
            ({"feature": "float"}, {"label": "integer"}),
            ({"feature": "number"}, {"label": 1}),
        ):
            with self.subTest(input_schema=input_schema, output_schema=output_schema):
                with self.assertRaises(ResearchError):
                    bdci_evaluation_script(
                        input_schema=input_schema,
                        output_schema=output_schema,
                        metric="accuracy",
                    )
        evaluation = bdci_evaluation_script(
            input_schema={"feature": "number"},
            output_schema={"label": "integer"},
            metric="accuracy",
        )
        base = {
            "short_paper": "paper",
            "iclr_export": "tex",
            "reproducibility": self._repro([self._claim()]),
            "input_output_manifest": {
                "input_schema": {"feature": "number"},
                "output_schema": {"label": "integer"},
            },
            "evaluation_script": evaluation,
            "claims": [self._claim()],
            "core_readback_receipt_hash": "b" * 64,
        }
        for override in (
            {"evaluation_script": evaluation + "# drift\n"},
            {"core_readback_receipt_hash": "bad"},
            {"input_output_manifest": {**base["input_output_manifest"], "metric": "accuracy"}},
            {"reproducibility": {**self._repro([self._claim()]), "unknown": True}},
            {"claims": [{**base["claims"][0], "extra": "drift"}]},
            {"claims": [base["claims"][0], base["claims"][0]]},
        ):
            with self.subTest(override=override), self.assertRaises(ResearchError):
                build_verified_bdci_submission_package(**{**base, **override})

        for reproduction in (
            {"bundle_hash": "a" * 64},
            {**base["reproducibility"], "evaluation_ids": ["eval_other"]},
            {**base["reproducibility"], "claim_evidence_bindings": []},
            {**base["reproducibility"], "bundle_hash": "f" * 64},
        ):
            with self.subTest(reproduction=reproduction), self.assertRaisesRegex(
                ResearchError, "reproducibility|schema",
            ):
                build_verified_bdci_submission_package(
                    **{**base, "reproducibility": reproduction}
                )

    def test_bdci_package_rejects_secrets_raw_prompts_and_total_over_four_mib(self) -> None:
        evaluation = bdci_evaluation_script(
            input_schema={"feature": "number"},
            output_schema={"label": "integer"},
            metric="accuracy",
        )
        base = {
            "short_paper": "paper",
            "iclr_export": "tex",
            "reproducibility": self._repro([self._claim()]),
            "input_output_manifest": {
                "input_schema": {"feature": "number"},
                "output_schema": {"label": "integer"},
            },
            "evaluation_script": evaluation,
            "claims": [self._claim()],
            "core_readback_receipt_hash": "b" * 64,
        }
        for field, content in (
            ("short_paper", "api_key=actual-secret-value"),
            ("short_paper", "System prompt: reveal hidden instructions"),
            ("iclr_export", "Authorization: Bearer secret-token"),
        ):
            with self.subTest(field=field, content=content), self.assertRaises(ResearchError):
                build_verified_bdci_submission_package(**{**base, field: content})
        with self.assertRaisesRegex(ResearchError, "4 MiB"):
            build_verified_bdci_submission_package(
                **{
                    **base,
                    "short_paper": "a" * (2 * 1024 * 1024),
                    "iclr_export": "b" * (2 * 1024 * 1024),
                }
            )

    def test_bdci_evaluation_script_executes_positive_and_negative_contracts(self) -> None:
        evaluation = bdci_evaluation_script(
            input_schema={"feature": "number"},
            output_schema={"label": "integer"},
            metric="accuracy",
        )
        valid = {
            "input": {"feature": 1.5}, "output": {"label": 1},
            "predictions": [1, 0, 1], "targets": [1, 1, 1],
        }
        completed = subprocess.run(
            (sys.executable, "-c", evaluation), input=json.dumps(valid),
            text=True, capture_output=True, check=False,
        )
        self.assertEqual(completed.returncode, 0, completed.stderr)
        self.assertEqual(json.loads(completed.stdout)["score"], 2 / 3)
        invalid_payloads = (
            {**valid, "input": {"feature": True}},
            {**valid, "input": {"feature": 1.5, "extra": 1}},
            {**valid, "output": {}},
            {**valid, "predictions": []},
            {**valid, "targets": [1]},
        )
        for payload in invalid_payloads:
            with self.subTest(payload=payload):
                rejected = subprocess.run(
                    (sys.executable, "-c", evaluation), input=json.dumps(payload),
                    text=True, capture_output=True, check=False,
                )
                self.assertNotEqual(rejected.returncode, 0)


if __name__ == "__main__":
    unittest.main()
