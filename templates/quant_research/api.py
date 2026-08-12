"""Framework-neutral handlers mounted by the shared Template Platform router."""

from __future__ import annotations

from typing import Any, Callable, Mapping

from .models import QuantContractError, canonical_sha256
from .repository import QuantRepository
from .trust import CoreReceiptVerifier, require_c0_verifier, require_core_receipt


API_PREFIX = "/api/v1/templates/quant_research"
RESOURCE_TYPES = {
    "universes": "MarketUniverse",
    "sources": "MarketDataSource",
    "snapshots": "MarketDataSnapshot",
    "theses": "ResearchThesis",
    "signals": "SignalDefinition",
    "candidates": "CandidateAsset",
    "portfolios": "PortfolioProposal",
    "risk": "RiskLimit",
    "protocols": "BacktestProtocol",
    "backtests": "BacktestRun",
    "trades": "TradeRecord",
    "metrics": "PerformanceMetric",
    "claims": "InvestmentClaim",
    "reports": "QuantReport",
    "receipts": "QuantReceipt",
}
ACTION_PERMISSIONS = {
    "data-import": "quant_research.permission.import_data",
    "snapshot": "quant_research.permission.execute",
    "research": "quant_research.permission.execute",
    "portfolio": "quant_research.permission.execute",
    "risk-check": "quant_research.permission.execute",
    "backtest": "quant_research.permission.execute",
    "resume": "quant_research.permission.execute",
    "report": "quant_research.permission.execute",
    "reconcile": "quant_research.permission.execute",
    "create": "quant_research.permission.execute",
    "configure": "quant_research.permission.execute",
    "evaluate": "quant_research.permission.execute",
    "construct": "quant_research.permission.execute",
    "propose": "quant_research.permission.execute",
}

UI_ACTIONS = (
    ("receipts", "resume"), ("universes", "create"),
    ("sources", "configure"), ("snapshots", "snapshot"),
    ("theses", "create"), ("signals", "evaluate"),
    ("portfolios", "construct"), ("risk", "risk-check"),
    ("protocols", "create"), ("backtests", "backtest"),
    ("reports", "report"), ("memory-candidates", "propose"),
    ("health", "reconcile"), ("settings", "configure"),
)


def register_api_routes(
    repository: QuantRepository,
    *,
    authorize: Callable[..., Mapping[str, Any]],
    prepare_action: Callable[..., Mapping[str, Any]],
    runtime_health: Callable[[], Mapping[str, Any]],
    read_memory_candidates: Callable[[str, str], tuple[Mapping[str, Any], ...]] | None = None,
    read_settings: Callable[[str, str], Mapping[str, Any]] | None = None,
    core_receipt_verifier: CoreReceiptVerifier,
) -> tuple[Mapping[str, Any], ...]:
    """Return concrete handlers for C0 router mounting.

    Mutating routes only create a Core governed prepared action. Execution is
    deliberately separate and must consume an approved action in the service.
    """

    verifier = require_c0_verifier(core_receipt_verifier)

    def _authorize_read(workspace_id: str, project_id: str) -> bool:
        envelope = authorize(
            workspace_id=workspace_id, project_id=project_id,
            permission="quant_research.permission.read",
        )
        try:
            require_core_receipt(
                envelope, verifier=verifier, purpose="quant.core.permission.read",
                bindings={
                    "workspace_id": workspace_id, "project_id": project_id,
                    "permission": "quant_research.permission.read", "decision": "allow",
                },
            )
        except QuantContractError:
            return False
        return True

    def list_resource(
        resource: str, *, workspace_id: str, project_id: str
    ) -> Mapping[str, Any]:
        if not _authorize_read(workspace_id, project_id):
            return {"status": "error", "items": [], "permission_denied": True,
                    "error_code": "template.permission_denied"}
        records = repository.list(RESOURCE_TYPES[resource], workspace_id, project_id)
        items = tuple(_api_record(item) for item in records)
        return {"status": "ready", "items": items, "resource": resource}

    def health(*, workspace_id: str, project_id: str) -> Mapping[str, Any]:
        if not _authorize_read(workspace_id, project_id):
            return {"status": "error", "items": [], "permission_denied": True,
                    "error_code": "template.permission_denied"}
        runtime = runtime_health()
        ready = runtime.get("status") in {"ready", "healthy"}
        return {
            "status": "ready" if ready else "degraded",
            "items": ({"id": "quant-runtime", **runtime},),
            "next_action": None if ready else "Reconcile shared openJiuwen runtime.",
        }

    def ancillary(
        resource: str, *, workspace_id: str, project_id: str
    ) -> Mapping[str, Any]:
        if not _authorize_read(workspace_id, project_id):
            return {"status": "error", "items": (), "permission_denied": True,
                    "error_code": "template.permission_denied"}
        if resource == "memory-candidates":
            items = (
                read_memory_candidates(workspace_id, project_id)
                if read_memory_candidates else ()
            )
        else:
            items = ((read_settings(workspace_id, project_id) if read_settings else {
                "id": "quant-settings", "research_only": True,
                "live_trading": False, "broker_order_execution": "deny",
            }),)
        return {"status": "ready", "items": items}

    def action(
        action_name: str,
        *,
        workspace_id: str,
        project_id: str,
        run_id: str,
        payload: Mapping[str, Any],
    ) -> Mapping[str, Any]:
        if action_name not in ACTION_PERMISSIONS:
            raise QuantContractError("unknown Quant API action")
        if payload.get("broker_order_execution") != "deny":
            raise QuantContractError("broker order execution must remain denied")
        if not isinstance(payload.get("idempotency_key"), str) or not payload["idempotency_key"]:
            raise QuantContractError("Quant API action requires idempotency_key")
        permission_name = ACTION_PERMISSIONS[action_name]
        action_hash = canonical_sha256({
            "schema_version": "quant-api-action/v1",
            "workspace_id": workspace_id,
            "project_id": project_id,
            "run_id": run_id,
            "action": action_name,
            "permission": permission_name,
            "payload": dict(payload),
        })
        permission = authorize(
            workspace_id=workspace_id,
            project_id=project_id,
            run_id=run_id,
            permission=permission_name,
            action=action_name,
            action_hash=action_hash,
        )
        permission_required = {
            "decision": "allow", "readback_ok": True,
            "workspace_id": workspace_id, "project_id": project_id,
            "run_id": run_id, "permission": permission_name,
            "action": action_name, "action_hash": action_hash,
        }
        require_core_receipt(
            permission, verifier=verifier, purpose="quant.core.permission.mutation",
            bindings=permission_required,
        )
        prepared = prepare_action(
            workspace_id=workspace_id,
            project_id=project_id,
            run_id=run_id,
            action=action_name,
            permission=permission_name,
            action_hash=action_hash,
            payload=dict(payload),
            idempotency_key=payload.get("idempotency_key"),
        )
        required = {
            "workspace_id": workspace_id, "project_id": project_id,
            "run_id": run_id, "action": action_name, "status": "prepared",
            "permission": permission_name, "permission_decision": "allow",
            "action_hash": action_hash, "approval_status": "pending",
            "readback_ok": True,
        }
        prepared_payload = prepared.get("payload") if isinstance(prepared, Mapping) else None
        if not isinstance(prepared_payload, Mapping):
            raise QuantContractError("Core prepared-action receipt lacks a payload")
        prepared_action_id = prepared_payload.get("prepared_action_id")
        approval_id = prepared_payload.get("approval_id")
        if not isinstance(prepared_action_id, str) or not prepared_action_id or not isinstance(approval_id, str) or not approval_id:
            raise QuantContractError("Core prepared-action readback failed")
        verified_prepared = require_core_receipt(
            prepared, verifier=verifier, purpose="quant.core.prepared_action.create",
            bindings={**required, "prepared_action_id": prepared_action_id, "approval_id": approval_id},
        )
        return {"status": "ready", "items": (verified_prepared,),
                "next_action": "Approve the prepared action in MIS Core."}

    routes: list[Mapping[str, Any]] = []
    for resource in RESOURCE_TYPES:
        routes.append({
            "method": "GET",
            "path": f"{API_PREFIX}/{resource}",
            "operation": f"{resource}.list",
            "handler": lambda *, workspace_id, project_id, _resource=resource: list_resource(
                _resource, workspace_id=workspace_id, project_id=project_id
            ),
        })
    routes.append({"method": "GET", "path": f"{API_PREFIX}/health",
                   "operation": "health.read", "handler": health})
    routes.append({
        "method": "GET", "path": f"{API_PREFIX}/memory-candidates",
        "operation": "memory-candidates.list",
        "handler": lambda *, workspace_id, project_id: ancillary(
            "memory-candidates", workspace_id=workspace_id, project_id=project_id
        ),
    })
    routes.append({
        "method": "GET", "path": f"{API_PREFIX}/settings",
        "operation": "settings.read",
        "handler": lambda *, workspace_id, project_id: ancillary(
            "settings", workspace_id=workspace_id, project_id=project_id
        ),
    })
    for action_name in ACTION_PERMISSIONS:
        routes.append({
            "method": "POST",
            "path": f"{API_PREFIX}/actions/{action_name}",
            "operation": f"actions.{action_name}",
            "handler": lambda *, workspace_id, project_id, run_id, payload,
            _action=action_name: action(
                _action, workspace_id=workspace_id, project_id=project_id,
                run_id=run_id, payload=payload,
            ),
        })
    for resource, action_name in UI_ACTIONS:
        routes.append({
            "method": "POST",
            "path": f"{API_PREFIX}/{resource}/{action_name}",
            "operation": f"{resource}.{action_name}",
            "handler": lambda *, workspace_id, project_id, run_id, payload,
            _action=action_name: action(
                _action, workspace_id=workspace_id, project_id=project_id,
                run_id=run_id, payload=payload,
            ),
        })
    return tuple(routes)


def _api_record(record: Mapping[str, Any]) -> Mapping[str, Any]:
    primary = next(
        (value for key, value in record.items()
         if key.endswith("_id") and key not in {"workspace_id", "project_id", "run_id"}),
        None,
    )
    if not isinstance(primary, str):
        raise QuantContractError("stored Quant record lacks API identity")
    evidence_keys = ("artifact_id", "artifact_ids")
    evaluation_keys = ("evaluation_id", "evaluation_ids", "risk_evaluation_id")
    artifacts: list[str] = []
    evaluations: list[str] = []
    for key in evidence_keys:
        value = record.get(key)
        artifacts.extend(value if isinstance(value, list) else [value] if isinstance(value, str) else [])
    for key in evaluation_keys:
        value = record.get(key)
        evaluations.extend(value if isinstance(value, list) else [value] if isinstance(value, str) else [])
    return {**record, "id": primary, "artifact_ids": tuple(dict.fromkeys(artifacts)),
            "evaluation_ids": tuple(dict.fromkeys(evaluations))}
