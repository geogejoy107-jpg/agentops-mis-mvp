from __future__ import annotations

from pathlib import Path
import atexit
import json
import os
import shutil
import sqlite3
import subprocess
import tempfile
import threading
from typing import Any, Mapping

from template_runtime.protocols import RuntimeReceipt, RuntimeRequest, RuntimeState
from templates.quant_research.models import (
    CoreRefs, MarketDataSource, MarketUniverse, RiskLimit, canonical_sha256,
)
from templates.quant_research.ports import MisEvidencePort, MisGovernancePort
from templates.quant_research.providers import (
    DataRequest, DelimitedFileProvider, SnapshotBuilder,
)
from templates.quant_research.repository import QuantRepository
from templates.quant_research.runtime import QuantRuntimeCoordinator
from templates.quant_research.memory import QuantMemoryPolicy
from templates.quant_research.service import (
    QuantResearchRequest, QuantResearchService, ROLE_OUTPUT_CONTRACTS,
)
from template_runtime.trust import build_core_receipt_verifier
from template_runtime.core_receipt_issuer import (
    CORE_RECEIPT_AUDIT_SCHEMA_SQL,
    CoreReceiptIssuer,
)


ROOT = Path(__file__).resolve().parents[3]
FIXTURE = ROOT / "templates/quant_research/fixtures/reference_market_bars.csv"
BASE_COMMIT = "484d9dd1145135a4fc7714d621566d6af6fb37e8"

CORE_RECEIPT_PURPOSES = (
    "quant.core.budget.reserve", "quant.core.execution.consume",
    "quant.core.runtime.receipt", "quant.core.runtime.reference",
    "quant.core.evidence.artifact.create", "quant.core.evidence.artifact.read",
    "quant.core.evidence.evaluation.create", "quant.core.evidence.evaluation.read",
    "quant.core.evidence.audit.create", "quant.core.evidence.audit.read",
    "quant.core.memory.candidate.create", "quant.core.memory.candidate.read",
    "quant.core.memory.candidate.invalidate", "quant.core.outbox.append",
    "quant.core.permission.read", "quant.core.permission.mutation",
    "quant.core.prepared_action.create", "quant.core.migration.authorize",
    "quant.core.lifecycle.receipt", "quant.core.official_data.receipt",
)


class CoreReceiptSigner:
    """Test-only Core signer; production code receives public keys only."""

    def __init__(self) -> None:
        self.root = Path(tempfile.mkdtemp(prefix="quant-core-receipt-test-"))
        atexit.register(shutil.rmtree, self.root, ignore_errors=True)
        self.openssl = shutil.which("openssl")
        if not self.openssl:
            raise RuntimeError("openssl is required for exact Core receipt tests")
        self.private_key = self.root / "private.pem"
        public_key = self.root / "public.pem"
        subprocess.run(
            [self.openssl, "genpkey", "-algorithm", "ed25519", "-out", str(self.private_key)],
            check=True, capture_output=True,
        )
        self.private_key.chmod(0o600)
        subprocess.run(
            [self.openssl, "pkey", "-in", str(self.private_key), "-pubout", "-out", str(public_key)],
            check=True, capture_output=True,
        )
        self.store = self.root / "trust.json"
        self.store.write_text(json.dumps({"keys": {"quant-test-core": {
            "algorithm": "ed25519", "revoked": False,
            "purposes": list(CORE_RECEIPT_PURPOSES),
            "public_key_pem": public_key.read_text(encoding="utf-8"),
        }}}), encoding="utf-8")
        self.store.chmod(0o600)
        self.database = self.root / "core.sqlite3"
        self.connection = sqlite3.connect(self.database, check_same_thread=False)
        self.connection.row_factory = sqlite3.Row
        self.connection.executescript(CORE_RECEIPT_AUDIT_SCHEMA_SQL)
        self.issuer = CoreReceiptIssuer(
            self.private_key,
            key_id="quant-test-core",
            trust_store_path=self.store,
            openssl=self.openssl,
        )
        self._lock = threading.Lock()
        os.environ["AGENTOPS_CORE_RECEIPT_TRUST_STORE"] = str(self.store)
        os.environ["AGENTOPS_DB_PATH"] = str(self.database)
        self.verifier = build_core_receipt_verifier(required=True)

    def envelope(self, purpose: str, values: Mapping[str, Any]) -> Mapping[str, Any]:
        with self._lock:
            document = dict(values)
            document.pop("authority", None)
            document.pop("core_audit_id", None)
            document.pop("issuer_key_id", None)
            document.pop("issuer_key_fingerprint", None)
            envelope = self.issuer.issue_audited(
                self.connection,
                document,
                purpose=purpose,
                created_at="2026-08-12T00:00:00Z",
            )
            self.connection.commit()
            return envelope


CORE_SIGNER = CoreReceiptSigner()


class FakeEvidence(MisEvidencePort):
    def __init__(self, signer: CoreReceiptSigner = CORE_SIGNER) -> None:
        self.signer = signer
        self.calls: dict[str, dict[str, Any]] = {}
        self.ids: dict[str, dict[str, Any]] = {}

    def _write(self, prefix: str, purpose: str, **kwargs: Any) -> Mapping[str, Any]:
        key = kwargs["idempotency_key"]
        previous = self.calls.get(key)
        if previous is not None and previous != kwargs:
            raise AssertionError("idempotency key reused with different evidence payload")
        self.calls[key] = dict(kwargs)
        record_id = f"{prefix}_{canonical_sha256(key)[:24]}"
        self.ids[record_id] = dict(kwargs)
        id_field = {"art": "artifact_id", "eval": "evaluation_id", "aud": "audit_id"}[prefix]
        return self.signer.envelope(purpose, {
            id_field: record_id, "run_id": kwargs["run_id"],
            **({"kind": kwargs["kind"], "content_hash": kwargs["content_hash"]} if prefix == "art" else {}),
            **({"evaluator": kwargs["evaluator"], "passed": kwargs["passed"],
                "artifact_ids": tuple(kwargs["artifact_ids"])} if prefix == "eval" else {}),
            **({"event_type": kwargs["event_type"], "refs": tuple(kwargs["refs"])} if prefix == "aud" else {}),
            "summary": kwargs["summary"], "metadata": kwargs["metadata"],
            "idempotency_key": kwargs["idempotency_key"], "status": "created",
        })

    def create_artifact(self, **kwargs: Any) -> Mapping[str, Any]:
        return self._write("art", "quant.core.evidence.artifact.create", **kwargs)

    def create_evaluation(self, **kwargs: Any) -> Mapping[str, Any]:
        return self._write("eval", "quant.core.evidence.evaluation.create", **kwargs)

    def create_audit(self, **kwargs: Any) -> Mapping[str, Any]:
        return self._write("aud", "quant.core.evidence.audit.create", **kwargs)

    def _by_id(self, record_id: str) -> dict[str, Any]:
        try:
            return self.ids[record_id]
        except KeyError as exc:
            raise AssertionError(f"unknown evidence id {record_id}") from exc

    def read_artifact(self, *, artifact_id: str, run_id: str, content_hash: str):
        values = self._by_id(artifact_id)
        return self.signer.envelope("quant.core.evidence.artifact.read", {
            "artifact_id": artifact_id,
            "run_id": values["run_id"],
            "content_hash": values["content_hash"],
            "kind": values["kind"],
        })

    def read_evaluation(self, *, evaluation_id: str, run_id: str, artifact_ids):
        values = self._by_id(evaluation_id)
        return self.signer.envelope("quant.core.evidence.evaluation.read", {
            "evaluation_id": evaluation_id,
            "run_id": values["run_id"],
            "artifact_ids": tuple(values["artifact_ids"]),
            "passed": values["passed"],
            "evaluator": values["evaluator"],
        })

    def read_audit(self, *, audit_id: str, run_id: str, refs):
        values = self._by_id(audit_id)
        return self.signer.envelope("quant.core.evidence.audit.read", {
            "audit_id": audit_id,
            "run_id": values["run_id"],
            "refs": tuple(values["refs"]),
            "event_type": values["event_type"],
        })


class FakeGovernance(MisGovernancePort):
    def __init__(self, *, official_allowed: bool = False, signer: CoreReceiptSigner = CORE_SIGNER) -> None:
        self.official_allowed = official_allowed
        self.signer = signer
        self.execution_calls: list[dict[str, Any]] = []

    def reserve_budget(self, **values: Any):
        return self.signer.envelope("quant.core.budget.reserve", {"reserved": True, **values})

    def verify_execution_context(self, **values: Any):
        self.execution_calls.append(dict(values))
        return self.signer.envelope("quant.core.execution.consume", {
            **values,
            "permission": values["required_permission"],
            "consume_once" if values["consume"] else "consumed_by_run": True,
            "prepared_action_status": "approved",
            "approval_status": "approved",
            "plan_verified": True,
            "run_status": "running",
            "permission_decision": "allow",
            "task_project_id": values["project_id"],
            "plan_task_id": values["task_id"],
            "run_plan_id": values["plan_id"],
            "run_project_id": values["project_id"],
            "run_identity_id": values["identity_id"],
            "permission_identity_id": values["identity_id"],
        })

    def verify_official_data_receipt(self, **values: Any):
        binding = canonical_sha256(values)
        return self.signer.envelope("quant.core.official_data.receipt", {
            **values,
            "decision": "accept" if self.official_allowed else "deny",
            "revocation_checked": True,
            "revoked": False,
            "data_binding_hash": binding,
            "verification_receipt_id": "verification:official-data",
        })

    def verify_runtime_receipt(self, *, receipt: RuntimeReceipt, workspace_id: str, run_id: str, **expected):
        role = expected["expected_role"]
        structured_output = {
            "schema_version": "quant-agent-output/v1",
            "role": role,
            **ROLE_OUTPUT_CONTRACTS[role],
        }
        output_hash = canonical_sha256(structured_output)
        return self.signer.envelope("quant.core.runtime.receipt", {
            "runtime_receipt_id": receipt.runtime_receipt_id,
            "runtime_request_id": expected["expected_request_id"],
            "request_hash": receipt.request_hash,
            "revision": receipt.revision,
            "previous_receipt_hash": receipt.previous_receipt_hash,
            "state": receipt.state.value,
            "role": role,
            "run_id": run_id,
            "output_ref": receipt.output_ref,
            "provider": expected["provider"],
            "model": expected["model"],
            "policy_hash": expected["policy_hash"],
            "upstream_version": receipt.upstream_version,
            "output_schema_version": receipt.output_schema_version,
            "receipt_hash": receipt.receipt_hash,
            "cost_usd": receipt.cost_usd,
            "input_tokens": receipt.input_tokens,
            "output_tokens": receipt.output_tokens,
            "reasoning_tokens": receipt.reasoning_tokens,
            "checkpoint_ref": receipt.checkpoint_ref,
            "event_ids": receipt.event_ids,
            "tool_call_ids": receipt.tool_call_ids,
            "approval_ids": receipt.approval_ids,
            "latency_ms": receipt.latency_ms,
            "created_at": receipt.created_at,
            "error_code": None,
            "output_hash": output_hash,
            "structured_output": structured_output,
        })

    def verify_runtime_reference(self, **values: Any):
        return self.signer.envelope("quant.core.runtime.reference", values)


class FakeRuntime:
    def health(self):
        return {"status": "ready", "runtime_contract": "openjiuwen-runtime/v1"}

    def start(self, request: RuntimeRequest) -> RuntimeReceipt:
        return RuntimeReceipt(
            runtime_receipt_id=f"rr_{canonical_sha256(request.runtime_request_id)[:24]}",
            runtime_request_id=request.runtime_request_id,
            request_hash=canonical_sha256(request),
            revision=1,
            previous_receipt_hash=None,
            state=RuntimeState.COMPLETED,
            provider=request.provider,
            model=request.model,
            upstream_version="test-double",
            output_schema_version=request.expected_output_schema_version,
            expected_output_schema=request.expected_output_schema,
            output_ref=f"artifact:{canonical_sha256(request.runtime_request_id)[:24]}",
            checkpoint_ref=None,
            event_ids=(),
            tool_call_ids=(),
            approval_ids=(),
            input_tokens=1,
            output_tokens=1,
            reasoning_tokens=0,
            cost_usd=0.01,
            latency_ms=1,
            receipt_hash=canonical_sha256({"runtime_request_id": request.runtime_request_id}),
            created_at="2026-08-12T00:00:00Z",
            error_code=None,
        )

    def interrupt(self, *args): raise AssertionError("not used")
    def resume(self, *args): raise AssertionError("not used")
    def cancel(self, *args): raise AssertionError("not used")
    def reconcile(self, *args): raise AssertionError("not used")


def make_runtime() -> QuantRuntimeCoordinator:
    return QuantRuntimeCoordinator(FakeRuntime())


class FakeCoreOutbox:
    def __init__(self, *, fail_readback: bool = False, signer: CoreReceiptSigner = CORE_SIGNER) -> None:
        self.fail_readback = fail_readback
        self.signer = signer

    def append_domain_event_in_transaction(self, *, connection, event):
        if not connection.in_transaction:
            raise AssertionError("domain transaction not active")
        payload = dict(event)
        key = event["idempotency_key"]
        connection.execute(
            """CREATE TABLE IF NOT EXISTS mis_core_outbox_test_double(
               idempotency_key TEXT PRIMARY KEY, payload_json TEXT NOT NULL,
               payload_hash TEXT NOT NULL)"""
        )
        payload_json = json.dumps(payload, sort_keys=True)
        connection.execute(
            "INSERT OR IGNORE INTO mis_core_outbox_test_double VALUES(?,?,?)",
            (key, payload_json, event["payload_hash"]),
        )
        stored = connection.execute(
            "SELECT payload_json FROM mis_core_outbox_test_double WHERE idempotency_key=?",
            (key,),
        ).fetchone()[0]
        if stored != payload_json:
            raise AssertionError("Core outbox idempotency conflict")
        if self.fail_readback:
            return {"verified": False}
        return self.signer.envelope("quant.core.outbox.append", {
            "owner": "mis_core",
            "workspace_id": event["workspace_id"],
            "idempotency_key": key, "correlation_id": event["correlation_id"],
            "sequence": event["sequence"], "payload_hash": event["payload_hash"],
            "event_id": "core-event:" + canonical_sha256(payload)[:24],
        })


class FakeMemoryCore:
    def __init__(self, signer: CoreReceiptSigner = CORE_SIGNER) -> None:
        self.signer = signer
        self.values: dict[str, dict[str, Any]] = {}
    def propose_candidate(self, **values):
        candidate_id = "memory-candidate:" + canonical_sha256(values)[:24]
        self.values[candidate_id] = {"candidate_id": candidate_id, **values}
        return self.signer.envelope("quant.core.memory.candidate.create", {
            "candidate_id": candidate_id, "workspace_id": values["workspace_id"],
            "project_id": values["project_id"], "run_id": values["run_id"],
            "template_id": values["template_id"],
            "statement_hash": canonical_sha256(values["statement"]),
            "source_refs": tuple(values["source_refs"]), "snapshot_hash": values["snapshot_hash"],
            "protocol_hash": values["protocol_hash"], "candidate_hash": values["candidate_hash"],
            "status": values["status"], "shared_memory_write": values["shared_memory_write"],
            "idempotency_key": values["idempotency_key"],
        })
    def read_candidate(self, *, candidate_id, workspace_id):
        values = self.values[candidate_id]
        return self.signer.envelope("quant.core.memory.candidate.read", {
            "candidate_id": candidate_id, "workspace_id": workspace_id,
            "candidate_hash": values["candidate_hash"], "status": values["status"],
            "source_refs": tuple(values["source_refs"]),
            "shared_memory_write": values["shared_memory_write"],
        })
    def mark_stale_or_superseded(self, **values):
        return self.signer.envelope("quant.core.memory.candidate.invalidate", {
            "candidate_id": values["candidate_id"], "workspace_id": values["workspace_id"],
            "status": "superseded" if values["superseded_by"] else "stale",
            "reason_hash": canonical_sha256(values["reason"]),
            "superseded_by": values["superseded_by"],
            "idempotency_key": values["idempotency_key"],
        })


def make_repository(*, core_outbox=None) -> QuantRepository:
    return QuantRepository(
        sqlite3.connect(":memory:"), core_outbox=core_outbox or FakeCoreOutbox(),
    )


def make_memory() -> QuantMemoryPolicy:
    return QuantMemoryPolicy(FakeMemoryCore())


def make_snapshot_builder_for_tests() -> SnapshotBuilder:
    """Receipt tests use the ordinary production builder."""

    os.environ["AGENTOPS_CORE_RECEIPT_TRUST_STORE"] = str(CORE_SIGNER.store)
    return SnapshotBuilder()


def make_service_for_tests(
    *, repository: QuantRepository, evidence: MisEvidencePort,
    runtime=None, governance=None, memory=None, data_cache=None,
) -> QuantResearchService:
    """Exercise the ordinary operator-configured production constructor."""

    os.environ["AGENTOPS_CORE_RECEIPT_TRUST_STORE"] = str(CORE_SIGNER.store)
    return QuantResearchService(
        repository=repository,
        evidence=evidence,
        runtime=runtime if runtime is not None else make_runtime(),
        governance=governance if governance is not None else FakeGovernance(),
        memory=memory if memory is not None else make_memory(),
        data_cache=data_cache,
    )


def make_provider(path: Path = FIXTURE) -> DelimitedFileProvider:
    return DelimitedFileProvider(
        path,
        provider_id="reference_file",
        dataset_id="reference_market_bars_v1",
        source_mode="reference_fixture",
        license="CC0-1.0",
    )


def make_request(*, workflow_id: str = "qwf_reference", transaction_cost_bps: float = 10.0, slippage_bps: float = 5.0) -> QuantResearchRequest:
    core = CoreRefs(
        workspace_id="local-demo",
        project_id="proj_quant",
        identity_id="identity:quant_operator",
        permission_id="permission:quant_execute",
        task_id="tsk_tpl_v1_quant_20260810",
        plan_id="plan_10933c0f5db7c407",
        run_id="run_quant_reference",
        prepared_action_id="prepared_action:quant_reference",
        approval_id="approval:quant_reference",
    )
    universe = MarketUniverse(
        universe_id="qun_reference",
        workspace_id=core.workspace_id,
        project_id=core.project_id,
        name="Reference point-in-time universe",
        symbols=("AAA", "BBB", "CCC"),
        effective_at="2026-01-02T00:00:00Z",
    )
    source = MarketDataSource(
        source_id="qds_reference",
        workspace_id=core.workspace_id,
        project_id=core.project_id,
        provider_id="reference_file",
        dataset_id="reference_market_bars_v1",
        source_mode="reference_fixture",
        license="CC0-1.0",
        refresh_policy="immutable_manual",
    )
    limit = RiskLimit(
        limit_id="qrl_reference",
        workspace_id=core.workspace_id,
        project_id=core.project_id,
        max_position_weight=0.6,
        max_sector_weight=0.8,
        max_turnover=1.0,
        max_drawdown=0.9,
        max_volatility=3.0,
        min_cash_weight=0.0,
        max_risk_budget=0.25,
    )
    return QuantResearchRequest(
        workflow_id=workflow_id,
        core=core,
        code_commit=BASE_COMMIT,
        universe=universe,
        source=source,
        data_request=DataRequest(
            dataset_id=source.dataset_id,
            symbols=universe.symbols,
            start_date="2026-01-02",
            end_date="2026-01-15",
            cutoff="2026-01-16T23:59:59Z",
            trading_calendar=(
                "2026-01-02", "2026-01-05", "2026-01-06", "2026-01-07",
                "2026-01-08", "2026-01-09", "2026-01-12", "2026-01-13",
                "2026-01-14", "2026-01-15",
            ),
        ),
        signal_lookback_sessions=3,
        portfolio_top_n=2,
        cash_weight=0.0,
        risk_budget=0.2,
        risk_limit=limit,
        backtest_start_date="2026-01-02",
        backtest_end_date="2026-01-15",
        out_of_sample_start="2026-01-12",
        rebalance_every=2,
        transaction_cost_bps=transaction_cost_bps,
        slippage_bps=slippage_bps,
        benchmark="equal_weight",
        seed=2026,
        runtime_request=RuntimeRequest(
            runtime_request_id=f"qrr_{workflow_id}",
            workspace_id=core.workspace_id,
            project_id=core.project_id,
            template_id="quant_research",
            profile_id="bdci_2026_quant",
            run_id=core.run_id,
            agent_id="quant_research.quant_research_lead",
            team_id="quant_research.production_team",
            provider="configured_provider",
            model="configured_model",
            policy_hash=canonical_sha256({"policy": "quant-runtime/v1"}),
            idempotency_key=f"quant-team:{workflow_id}",
            checkpoint_ref=None,
            input_ref="artifact:quant-team-input",
        ),
    )
