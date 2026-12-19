"""Reproducibility, manuscript and Research Receipt export builders."""

from __future__ import annotations

from collections.abc import Mapping, Sequence
import hashlib
import json
import re
from typing import Any, Protocol, runtime_checkable

from .contracts import ResearchError, canonical_hash
from .trust import (
    CoreReceiptVerifier,
    reject_sensitive_text,
    reject_untrusted_payload,
    require_core_receipt,
)


_SHA256 = re.compile(r"^[0-9a-f]{64}$")
_SCHEMA_FIELD = re.compile(r"^[A-Za-z_][A-Za-z0-9_.-]{0,63}$")
_RECORD_ID = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.:-]{0,127}$")
_SCHEMA_TYPES = frozenset({"number", "integer", "string", "array", "object", "boolean"})
_MAX_SCHEMA_FIELDS = 64
_MAX_CLAIMS = 256
_MAX_DOCUMENT_BYTES = 2 * 1024 * 1024
_MAX_EVALUATION_SCRIPT_BYTES = 256 * 1024
_MAX_PACKAGE_BYTES = 4 * 1024 * 1024
_BDCI_PATHS = (
    "evaluation/evaluate.py",
    "paper/iclr-export.tex",
    "paper/short-paper.md",
    "submission/claims.json",
    "submission/input-output-manifest.json",
    "submission/reproducibility.json",
)
_REPRODUCIBILITY_FIELDS = frozenset({
    "schema_version", "protocol", "attempt_refs", "metric_refs", "artifacts",
    "claim_refs", "contains_raw_prompts_or_secrets", "core_readback_receipt_hash",
    "core_evidence_chain_hash", "evaluation_ids", "reviewer_ids", "bundle_hash",
    "claim_evidence_bindings",
})
_RAW_PROMPT_KEY = re.compile(
    r"(?:^|[_-])(?:raw[_-]?)?(?:prompt|response|completion)(?:$|[_-])", re.I,
)
_RAW_PROMPT_TEXT = re.compile(
    r"(?im)^\s*(?:raw[ _-]?)?(?:system|developer|user|assistant|model)?[ _-]?"
    r"(?:prompt|response|completion)\s*[:=]",
)
_SENSITIVE_TEXT_HINTS = (
    "sk-", "ghp_", "gho_", "ghu_", "ghs_", "ghr_", "bearer ",
    "agtok_", "agtsess_", "akia", "asia", "aiza", "private key",
    "authorization", "password", "passwd", "secret", "token", "credential",
    "api_key", "api-key", "api key", "client_secret", "database_url", "://",
)


@runtime_checkable
class ExportEvidencePort(Protocol):
    def verify_export_evidence(self, *, export_kind: str, references: Mapping[str, Sequence[str]]) -> Mapping[str, Any]: ...


def _verified_export(port: ExportEvidencePort, kind: str, references: Mapping[str, Sequence[str]], trust: CoreReceiptVerifier) -> str:
    if not isinstance(port, ExportEvidencePort):
        raise ResearchError("research.export_core_readback_missing", "export requires a MIS Core evidence readback port")
    normalized = {key: list(map(str, value)) for key, value in sorted(references.items())}
    reject_untrusted_payload(normalized, path=f"export.{kind}.references")
    expected_reference_hash = canonical_hash({"export_kind": kind, "references": normalized})
    receipt = require_core_receipt(port.verify_export_evidence(export_kind=kind, references=references), trust=trust, purpose="research.export-evidence/v1", bindings={"verified": True, "export_kind": kind, "reference_hash": expected_reference_hash})
    return str(receipt["receipt_hash"])


def reproducibility_bundle(*, protocol: Mapping[str, Any], attempts: Sequence[Mapping[str, Any]], metrics: Sequence[Mapping[str, Any]], artifacts: Sequence[Mapping[str, Any]], claims: Sequence[Mapping[str, Any]], evidence_port: ExportEvidencePort, trust: CoreReceiptVerifier) -> Mapping[str, Any]:
    required_protocol = {"protocol_hash", "code_commit", "dataset_version", "environment_lock_hash", "seeds"}
    missing = sorted(required_protocol - protocol.keys())
    if missing:
        raise ResearchError("research.reproducibility_incomplete", "protocol missing: " + ", ".join(missing))
    for artifact in artifacts:
        if not artifact.get("sha256") or not artifact.get("artifact_id"):
            raise ResearchError("research.artifact_integrity_missing", "every artifact requires Core ID and sha256")
    readback_hash = _verified_export(evidence_port, "reproducibility", {"protocol_hashes": [str(protocol.get("protocol_hash") or "")], "code_commits": [str(protocol.get("code_commit") or "")], "dataset_versions": [str(protocol.get("dataset_version") or "")], "environment_lock_hashes": [str(protocol.get("environment_lock_hash") or "")], "attempt_ids": [str(item.get("job_attempt_id") or "") for item in attempts], "metric_ids": [str(item.get("metric_snapshot_id") or "") for item in metrics], "artifact_ids": [str(item.get("artifact_id") or "") for item in artifacts], "artifact_sha256s": [str(item.get("sha256") or "") for item in artifacts], "claim_ids": [str(item.get("research_claim_id") or "") for item in claims], "evaluation_ids": [str(item.get("evaluation_id") or "") for item in claims], "reviewer_ids": [str(item.get("reviewer_id") or "") for item in claims]}, trust)
    manifest = {
        "schema_version": "research-reproducibility-bundle/v1",
        "protocol": dict(protocol),
        "attempt_refs": [item.get("job_attempt_id") for item in attempts],
        "metric_refs": [item.get("metric_snapshot_id") for item in metrics],
        "artifacts": [{"artifact_id": item.get("artifact_id"), "sha256": item.get("sha256"), "media_type": item.get("media_type")} for item in artifacts],
        "claim_refs": [item.get("research_claim_id") for item in claims],
        "contains_raw_prompts_or_secrets": False,
        "core_readback_receipt_hash": readback_hash,
    }
    return {**manifest, "bundle_hash": canonical_hash(manifest)}


def manuscript_section(*, section: str, content_artifact_id: str, claim_ids: Sequence[str], figure_artifact_ids: Sequence[str], table_artifact_ids: Sequence[str], citations: Sequence[Mapping[str, str]], evidence_port: ExportEvidencePort, trust: CoreReceiptVerifier) -> Mapping[str, Any]:
    if section not in {"abstract", "introduction", "related_work", "method", "experiments", "results", "limitations", "conclusion"}:
        raise ResearchError("research.invalid_manuscript_section", "unsupported manuscript section")
    if section in {"method", "experiments", "results"} and not claim_ids:
        raise ResearchError("research.unsupported_manuscript", "evidence-bearing sections require claim references")
    if any(not item.get("literature_id") or not item.get("locator") for item in citations):
        raise ResearchError("research.citation_locator_missing", "citations require source and locator")
    readback_hash = _verified_export(evidence_port, "manuscript", {"artifact_ids": [content_artifact_id, *figure_artifact_ids, *table_artifact_ids], "claim_ids": list(claim_ids), "literature_ids": [str(item.get("literature_id") or "") for item in citations], "citation_locators": [str(item.get("locator") or "") for item in citations], "source_excerpt_hashes": [str(item.get("source_excerpt_hash") or "") for item in citations]}, trust)
    value = {"section": section, "content_artifact_id": content_artifact_id, "claim_ids": list(claim_ids), "figure_artifact_ids": list(figure_artifact_ids), "table_artifact_ids": list(table_artifact_ids), "citations": [dict(item) for item in citations], "core_readback_receipt_hash": readback_hash}
    return {**value, "section_hash": canonical_hash(value)}


def research_receipt(*, core_refs: Mapping[str, str], protocol_hash: str, experiment_id: str, trial_ids: Sequence[str], attempt_ids: Sequence[str], artifact_ids: Sequence[str], evaluation_ids: Sequence[str], claim_ids: Sequence[str], reviewer_ids: Sequence[str], external_integrations: Sequence[Mapping[str, Any]], evidence_port: ExportEvidencePort, trust: CoreReceiptVerifier) -> Mapping[str, Any]:
    required_core = {"workspace_id", "project_id", "task_id", "plan_id", "run_id", "audit_id"}
    if sorted(required_core - core_refs.keys()):
        raise ResearchError("research.receipt_core_refs_missing", "Research Receipt must bind MIS Core authority")
    references = {"workspace_ids": [core_refs["workspace_id"]], "project_ids": [core_refs["project_id"]], "task_ids": [core_refs["task_id"]], "plan_ids": [core_refs["plan_id"]], "run_ids": [core_refs["run_id"]], "audit_ids": [core_refs["audit_id"]], "protocol_hashes": [protocol_hash], "experiment_ids": [experiment_id], "trial_ids": list(trial_ids), "attempt_ids": list(attempt_ids), "artifact_ids": list(artifact_ids), "evaluation_ids": list(evaluation_ids), "claim_ids": list(claim_ids), "reviewer_ids": list(reviewer_ids), "external_integrations_hashes": [canonical_hash([dict(item) for item in external_integrations])]}
    readback_hash = _verified_export(evidence_port, "research_receipt", references, trust)
    value = {
        "schema_version": "research-receipt/v1",
        "template_version": "1.0.0",
        "core_refs": dict(core_refs),
        "protocol_hash": protocol_hash,
        "experiment_id": experiment_id,
        "trial_ids": list(trial_ids),
        "job_attempt_ids": list(attempt_ids),
        "artifact_ids": list(artifact_ids),
        "evaluation_ids": list(evaluation_ids),
        "claim_ids": list(claim_ids),
        "reviewer_ids": list(reviewer_ids),
        "external_integrations": [dict(item) for item in external_integrations],
        "canonical": False,
        "core_readback_receipt_hash": readback_hash,
    }
    return {**value, "receipt_hash": canonical_hash(value)}


@runtime_checkable
class SubmissionEvidencePort(Protocol):
    def verify_submission_evidence(self, *, references: Mapping[str, Sequence[str]]) -> Mapping[str, Any]: ...


def _validated_bdci_schema(value: Mapping[str, Any], *, label: str) -> dict[str, str]:
    if not isinstance(value, Mapping) or not 1 <= len(value) <= _MAX_SCHEMA_FIELDS:
        raise ResearchError(
            "research.bdci_evaluation_invalid",
            f"{label} must contain between 1 and {_MAX_SCHEMA_FIELDS} fields",
        )
    normalized: dict[str, str] = {}
    for raw_key, raw_kind in value.items():
        if not isinstance(raw_key, str) or _SCHEMA_FIELD.fullmatch(raw_key) is None:
            raise ResearchError(
                "research.bdci_evaluation_invalid", f"{label} field name is invalid",
            )
        if not isinstance(raw_kind, str) or raw_kind not in _SCHEMA_TYPES:
            raise ResearchError(
                "research.bdci_evaluation_invalid", f"{label} field type is invalid",
            )
        normalized[raw_key] = raw_kind
    return {key: normalized[key] for key in sorted(normalized)}


def bdci_evaluation_script(*, input_schema: Mapping[str, Any], output_schema: Mapping[str, Any], metric: str) -> str:
    if not isinstance(metric, str) or metric != "accuracy":
        raise ResearchError(
            "research.bdci_evaluation_invalid", "BDCI evaluation metric must be accuracy",
        )
    configuration = json.dumps(
        {
            "input_schema": _validated_bdci_schema(input_schema, label="input_schema"),
            "output_schema": _validated_bdci_schema(output_schema, label="output_schema"),
            "metric": metric,
        },
        ensure_ascii=False,
        sort_keys=True,
        separators=(",", ":"),
        allow_nan=False,
    )
    return "\n".join((
        "#!/usr/bin/env python3", "import json,math,sys", f"CONFIG={configuration!r}", "cfg=json.loads(CONFIG)", "payload=json.load(sys.stdin)",
        "if not isinstance(payload,dict) or not isinstance(payload.get('input'),dict) or not isinstance(payload.get('output'),dict): raise SystemExit('input/output objects required')",
        "def validate(obj,schema):",
        "  if set(obj)!=set(schema): raise SystemExit('object fields must exactly match schema')",
        "  for key,kind in schema.items():",
        "    types={'number':(int,float),'integer':int,'string':str,'array':list,'object':dict,'boolean':bool}",
        "    if isinstance(obj[key],bool) and kind in ('number','integer'): raise SystemExit('invalid field: '+key)",
        "    if not isinstance(obj[key],types[kind]): raise SystemExit('invalid field: '+key)",
        "    if kind=='number' and not math.isfinite(float(obj[key])): raise SystemExit('non-finite field: '+key)",
        "validate(payload['input'],cfg['input_schema']); validate(payload['output'],cfg['output_schema'])",
        "pred=payload.get('predictions'); truth=payload.get('targets')",
        "if cfg['metric']=='accuracy':",
        "  if not isinstance(pred,list) or not isinstance(truth,list) or not pred or len(pred)!=len(truth) or len(pred)>1000000: raise SystemExit('accuracy requires equal bounded non-empty predictions/targets')",
        "  if any(isinstance(v,(list,dict)) or isinstance(v,float) and not math.isfinite(v) for v in pred+truth): raise SystemExit('accuracy labels must be finite scalars')",
        "  score=sum(a==b for a,b in zip(pred,truth))/len(truth)",
        "else: raise SystemExit('unsupported metric')",
        "json.dump({'metric':cfg['metric'],'score':score,'accepted':True},sys.stdout,sort_keys=True)", ""))


def _reject_raw_prompt_fields(value: Any, *, path: str) -> None:
    if isinstance(value, Mapping):
        for key, child in value.items():
            if key == "contains_raw_prompts_or_secrets" and child is False:
                continue
            if _RAW_PROMPT_KEY.search(str(key)):
                raise ResearchError(
                    "research.bdci_sensitive_content",
                    f"{path}.{key} cannot contain raw prompt or response material",
                )
            _reject_raw_prompt_fields(child, path=f"{path}.{key}")
    elif isinstance(value, (list, tuple)):
        for index, child in enumerate(value):
            _reject_raw_prompt_fields(child, path=f"{path}[{index}]")


def _bounded_text(value: Any, *, label: str, maximum_bytes: int) -> str:
    if not isinstance(value, str) or not value.strip():
        raise ResearchError(
            "research.bdci_submission_incomplete", f"{label} is required",
        )
    encoded = value.encode("utf-8")
    if len(encoded) > maximum_bytes:
        raise ResearchError(
            "research.bdci_package_too_large", f"{label} exceeds its byte limit",
        )
    lowered = value.lower()
    if any(hint in lowered for hint in _SENSITIVE_TEXT_HINTS):
        reject_sensitive_text(value, path=f"bdci_submission.{label}")
    if any(marker in lowered for marker in ("prompt", "response", "completion")) and _RAW_PROMPT_TEXT.search(value):
        raise ResearchError(
            "research.bdci_sensitive_content",
            f"{label} contains raw prompt or response material",
        )
    return value


def _validated_bdci_inputs(
    *,
    short_paper: str,
    iclr_export: str,
    reproducibility: Mapping[str, Any],
    input_output_manifest: Mapping[str, Any],
    evaluation_script: str,
    claims: Sequence[Mapping[str, Any]],
) -> tuple[str, str, dict[str, Any], dict[str, Any], str, list[dict[str, Any]]]:
    if isinstance(short_paper, str) and isinstance(iclr_export, str):
        # At equality, the four required JSON/script entries necessarily push
        # the complete six-entry package over the hard total budget.
        if len(short_paper.encode("utf-8")) + len(iclr_export.encode("utf-8")) >= _MAX_PACKAGE_BYTES:
            raise ResearchError(
                "research.bdci_package_too_large", "submission package exceeds 4 MiB",
            )
    paper = _bounded_text(short_paper, label="short_paper", maximum_bytes=_MAX_DOCUMENT_BYTES)
    iclr = _bounded_text(iclr_export, label="iclr_export", maximum_bytes=_MAX_DOCUMENT_BYTES)
    # Preserve the public API's fail-closed Claim-gate priority: unsupported or
    # incomplete Claims are rejected before any package/schema construction.
    if not isinstance(claims, (list, tuple)) or not 1 <= len(claims) <= _MAX_CLAIMS:
        raise ResearchError(
            "research.bdci_unsupported_claim", "submission requires a bounded Claim list",
        )
    if any(
        not isinstance(item, Mapping)
        or item.get("status") != "supported"
        or not item.get("research_claim_id")
        or not item.get("evidence")
        for item in claims
    ):
        raise ResearchError(
            "research.bdci_unsupported_claim",
            "submission contains a Claim without passed Core Evaluation",
        )
    if not isinstance(input_output_manifest, Mapping) or set(input_output_manifest) != {
        "input_schema", "output_schema",
    }:
        raise ResearchError(
            "research.bdci_submission_incomplete",
            "input/output manifest must contain only input_schema and output_schema",
        )
    manifest = {
        "input_schema": _validated_bdci_schema(
            input_output_manifest["input_schema"], label="input_schema",
        ),
        "output_schema": _validated_bdci_schema(
            input_output_manifest["output_schema"], label="output_schema",
        ),
    }
    expected_script = bdci_evaluation_script(
        input_schema=manifest["input_schema"],
        output_schema=manifest["output_schema"],
        metric="accuracy",
    )
    if not isinstance(evaluation_script, str) or evaluation_script != expected_script:
        raise ResearchError(
            "research.bdci_evaluation_invalid",
            "evaluation script must be the exact deterministic accuracy builder output",
        )
    if len(evaluation_script.encode("utf-8")) > _MAX_EVALUATION_SCRIPT_BYTES:
        raise ResearchError(
            "research.bdci_package_too_large", "evaluation script exceeds its byte limit",
        )
    required_reproduction = {
        "bundle_hash", "claim_evidence_bindings", "evaluation_ids", "reviewer_ids",
        "contains_raw_prompts_or_secrets",
    }
    if (
        not isinstance(reproducibility, Mapping)
        or not required_reproduction.issubset(reproducibility)
        or not set(reproducibility).issubset(_REPRODUCIBILITY_FIELDS)
    ):
        raise ResearchError(
            "research.bdci_submission_incomplete", "reproducibility schema is invalid",
        )
    reproduction = dict(reproducibility)
    try:
        json.dumps(
            reproduction, ensure_ascii=False, sort_keys=True, separators=(",", ":"),
            allow_nan=False,
        )
    except (TypeError, ValueError) as exc:
        raise ResearchError(
            "research.bdci_submission_incomplete",
            "reproducibility must be deterministic finite JSON",
        ) from exc
    if _SHA256.fullmatch(str(reproduction.get("bundle_hash") or "")) is None:
        raise ResearchError(
            "research.bdci_submission_incomplete",
            "reproducibility requires a SHA-256 bundle hash",
        )
    for hash_field in ("core_readback_receipt_hash", "core_evidence_chain_hash"):
        if hash_field in reproduction and _SHA256.fullmatch(
            str(reproduction[hash_field])
        ) is None:
            raise ResearchError(
                "research.bdci_submission_incomplete",
                f"reproducibility {hash_field} must be SHA-256",
            )
    for id_field in ("evaluation_ids", "reviewer_ids"):
        if id_field in reproduction:
            identifiers = reproduction[id_field]
            if (
                not isinstance(identifiers, list)
                or not identifiers
                or identifiers != sorted(set(identifiers))
                or any(
                    not isinstance(item, str) or _RECORD_ID.fullmatch(item) is None
                    for item in identifiers
                )
            ):
                raise ResearchError(
                    "research.bdci_submission_incomplete",
                    f"reproducibility {id_field} must be sorted unique Core IDs",
                )
    if "contains_raw_prompts_or_secrets" in reproduction and reproduction[
        "contains_raw_prompts_or_secrets"
    ] is not False:
        raise ResearchError(
            "research.bdci_sensitive_content",
            "reproducibility must explicitly omit raw prompts and secrets",
        )
    normalized_claims: list[dict[str, Any]] = []
    seen_claims: set[str] = set()
    seen_evaluations: set[str] = set()
    for item in claims:
        if not isinstance(item, Mapping) or set(item) != {
            "research_claim_id", "status", "evidence",
        }:
            raise ResearchError(
                "research.bdci_unsupported_claim", "submission Claim schema is invalid",
            )
        claim_id = str(item["research_claim_id"])
        if (
            item["status"] != "supported"
            or _RECORD_ID.fullmatch(claim_id) is None
            or claim_id in seen_claims
        ):
            raise ResearchError(
                "research.bdci_unsupported_claim",
                "submission contains a Claim without unique passed Core Evaluation",
            )
        seen_claims.add(claim_id)
        evidence = item["evidence"]
        if not isinstance(evidence, list) or not evidence:
            raise ResearchError(
                "research.bdci_unsupported_claim",
                "submission Claim requires complete evidence bindings",
            )
        normalized_evidence: list[dict[str, Any]] = []
        seen_evidence: set[str] = set()
        for binding in evidence:
            expected = {
                "claim_evidence_id", "job_attempt_id", "seed", "role",
                "evaluation_id", "metric_artifact_id",
                "figure_table_artifact_id", "reviewer_id",
            }
            if not isinstance(binding, Mapping) or set(binding) != expected:
                raise ResearchError(
                    "research.bdci_unsupported_claim",
                    "submission Claim evidence schema is invalid",
                )
            normalized = dict(binding)
            evidence_id = str(normalized["claim_evidence_id"])
            evaluation_id = str(normalized["evaluation_id"])
            ids = [
                evidence_id, str(normalized["job_attempt_id"]), evaluation_id,
                str(normalized["metric_artifact_id"]),
                str(normalized["figure_table_artifact_id"]),
                str(normalized["reviewer_id"]),
            ]
            if (
                any(_RECORD_ID.fullmatch(value) is None for value in ids)
                or evidence_id in seen_evidence
                or evaluation_id in seen_evaluations
                or isinstance(normalized["seed"], bool)
                or not isinstance(normalized["seed"], int)
                or normalized["role"] not in {"baseline", "candidate"}
            ):
                raise ResearchError(
                    "research.bdci_unsupported_claim",
                    "submission Claim evidence binding is invalid or duplicated",
                )
            seen_evidence.add(evidence_id)
            seen_evaluations.add(evaluation_id)
            normalized_evidence.append(normalized)
        normalized_evidence.sort(
            key=lambda value: (
                value["role"], value["seed"], value["claim_evidence_id"],
            )
        )
        normalized_claims.append({
            "research_claim_id": claim_id,
            "status": "supported",
            "evidence": normalized_evidence,
        })
    normalized_claims.sort(key=lambda item: item["research_claim_id"])
    expected_evaluations = sorted(
        binding["evaluation_id"]
        for item in normalized_claims
        for binding in item["evidence"]
    )
    expected_reviewers = sorted({
        binding["reviewer_id"]
        for item in normalized_claims
        for binding in item["evidence"]
    })
    if (
        reproduction["claim_evidence_bindings"] != normalized_claims
        or reproduction["evaluation_ids"] != expected_evaluations
        or reproduction["reviewer_ids"] != expected_reviewers
        or (
            "claim_refs" in reproduction
            and reproduction["claim_refs"] != [
                item["research_claim_id"] for item in normalized_claims
            ]
        )
    ):
        raise ResearchError(
            "research.bdci_reproducibility_mismatch",
            "reproducibility must exactly bind the submitted Claims and Evaluations",
        )
    supplied_bundle_hash = reproduction.pop("bundle_hash")
    expected_bundle_hash = canonical_hash(reproduction)
    reproduction["bundle_hash"] = supplied_bundle_hash
    if supplied_bundle_hash != expected_bundle_hash:
        raise ResearchError(
            "research.bdci_reproducibility_mismatch",
            "reproducibility bundle hash does not match its canonical payload",
        )
    structured = {"reproducibility": reproduction, "claims": normalized_claims}
    reject_untrusted_payload(structured, path="bdci_submission")
    _reject_raw_prompt_fields(structured, path="bdci_submission")
    return paper, iclr, reproduction, manifest, evaluation_script, normalized_claims


def build_verified_bdci_submission_package(
    *,
    short_paper: str,
    iclr_export: str,
    reproducibility: Mapping[str, Any],
    input_output_manifest: Mapping[str, Any],
    evaluation_script: str,
    claims: Sequence[Mapping[str, Any]],
    core_readback_receipt_hash: str,
) -> Mapping[str, Any]:
    """Build a bounded package after exact Core evidence readback."""

    if _SHA256.fullmatch(str(core_readback_receipt_hash)) is None:
        raise ResearchError(
            "research.bdci_core_readback_invalid",
            "submission requires a SHA-256 Core readback receipt hash",
        )
    paper, iclr, reproduction, manifest, script, normalized_claims = _validated_bdci_inputs(
        short_paper=short_paper,
        iclr_export=iclr_export,
        reproducibility=reproducibility,
        input_output_manifest=input_output_manifest,
        evaluation_script=evaluation_script,
        claims=claims,
    )
    raw_files = {
        "paper/short-paper.md": paper,
        "paper/iclr-export.tex": iclr,
        "evaluation/evaluate.py": script,
        "submission/input-output-manifest.json": json.dumps(
            manifest, ensure_ascii=False, sort_keys=True, separators=(",", ":"),
            allow_nan=False,
        ),
        "submission/reproducibility.json": json.dumps(
            reproduction, ensure_ascii=False, sort_keys=True, separators=(",", ":"),
            allow_nan=False,
        ),
        "submission/claims.json": json.dumps(
            normalized_claims, ensure_ascii=False, sort_keys=True, separators=(",", ":"),
            allow_nan=False,
        ),
    }
    files = {path: raw_files[path] for path in sorted(raw_files)}
    if tuple(files) != _BDCI_PATHS or len(files) != len(set(files)):
        raise ResearchError(
            "research.bdci_package_invalid", "submission paths are not exact and unique",
        )
    encoded = {path: content.encode("utf-8") for path, content in files.items()}
    total_size = sum(map(len, encoded.values()))
    if total_size > _MAX_PACKAGE_BYTES:
        raise ResearchError(
            "research.bdci_package_too_large", "submission package exceeds 4 MiB",
        )
    entries = [
        {"path": path, "sha256": hashlib.sha256(encoded[path]).hexdigest(), "size_bytes": len(encoded[path])}
        for path in files
    ]
    package_manifest = {
        "schema_version": "bdci-2026-submission/v1",
        "entries": entries,
        "required_outputs": [
            "short_paper", "iclr_export", "reproducibility_bundle",
            "evaluation_script", "input_output_manifest", "submission_package",
        ],
        "core_readback_receipt_hash": core_readback_receipt_hash,
        "contains_raw_prompts_or_secrets": False,
        "total_size_bytes": total_size,
    }
    return {"manifest": package_manifest, "files": files, "package_hash": canonical_hash(package_manifest)}


def bdci_submission_package(*, short_paper: str, iclr_export: str, reproducibility: Mapping[str, Any], input_output_manifest: Mapping[str, Any], evaluation_script: str, claims: Sequence[Mapping[str, Any]], evidence_port: SubmissionEvidencePort, trust: CoreReceiptVerifier) -> Mapping[str, Any]:
    paper, iclr, reproduction, manifest, script, normalized_claims = _validated_bdci_inputs(
        short_paper=short_paper, iclr_export=iclr_export,
        reproducibility=reproducibility,
        input_output_manifest=input_output_manifest,
        evaluation_script=evaluation_script, claims=claims,
    )
    if not isinstance(evidence_port, SubmissionEvidencePort):
        raise ResearchError("research.bdci_core_readback_missing", "submission requires a MIS Core evidence readback port")
    claim_ids = [item["research_claim_id"] for item in normalized_claims]
    references = {
        "claim_ids": claim_ids,
        "evaluation_ids": sorted(
            binding["evaluation_id"]
            for item in normalized_claims
            for binding in item["evidence"]
        ),
        "reproducibility_bundle_hashes": [str(reproduction["bundle_hash"])],
        "input_output_manifest_hashes": [canonical_hash(manifest)],
        "evaluation_script_hashes": [hashlib.sha256(script.encode("utf-8")).hexdigest()],
        "short_paper_hashes": [hashlib.sha256(paper.encode("utf-8")).hexdigest()],
        "iclr_export_hashes": [hashlib.sha256(iclr.encode("utf-8")).hexdigest()],
    }
    expected_reference_hash = canonical_hash({"submission_kind": "bdci_2026", "references": {key: list(value) for key, value in sorted(references.items())}})
    readback = require_core_receipt(evidence_port.verify_submission_evidence(references=references), trust=trust, purpose="research.bdci-submission-evidence/v1", bindings={"verified": True, "reference_hash": expected_reference_hash})
    if sorted(readback.get("claim_ids") or ()) != sorted(claim_ids):
        raise ResearchError("research.bdci_core_readback_invalid", "submission Claims, Evaluations and Artifacts did not pass MIS Core readback")
    return build_verified_bdci_submission_package(
        short_paper=paper,
        iclr_export=iclr,
        reproducibility=reproduction,
        input_output_manifest=manifest,
        evaluation_script=script,
        claims=normalized_claims,
        core_readback_receipt_hash=str(readback["receipt_hash"]),
    )
