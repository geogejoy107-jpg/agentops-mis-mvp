"""Independent reference score, replay and leakage evaluators."""

from __future__ import annotations

import json
import re
import unicodedata
from typing import Any, Mapping, Sequence

from .models import CareerState, content_hash

_FUTURE_KEYS = {
    "future_events",
    "event_schedule",
    "next_events",
    "hidden_state",
    "rng_state",
    "all_events",
}
_FUTURE_KEY_FRAGMENTS = ("future", "hidden", "unobserved", "lookahead", "next_event", "rng_state")

_OBSERVATION_KEYS = frozenset({
    "schema_version", "episode_id", "observed_through_month", "state_month",
    "state_hash", "current_event", "organization", "relationships", "skills",
    "health", "wealth", "performance", "active_risks", "legal_actions",
    "future_fields_omitted", "field_provenance",
})
_PROVENANCE_KEYS = frozenset({
    "current_event", "organization", "relationships", "skills", "health",
    "wealth", "performance", "active_risks", "legal_actions",
})
_OBJECT_KEYS = {
    "current_event": frozenset({"event_id", "month", "kind", "summary", "observed"}),
    "organization": frozenset({"role", "level", "tenure_months"}),
    "relationships": frozenset({"manager", "peers", "network"}),
    "skills": frozenset({"technical", "leadership", "communication"}),
    "health": frozenset({"energy", "stress"}),
    "wealth": frozenset({"cash", "income", "expense"}),
}
_RISK_KEYS = frozenset({"risk_id", "month", "kind", "severity", "status", "source_ref"})
_SHA256_RE = re.compile(r"^[0-9a-f]{64}$")


def _is_integer(value: Any) -> bool:
    return isinstance(value, int) and not isinstance(value, bool)


def _require_scalar(
    violations: list[str], value: Any, *, path: str, kind: type,
    minimum: int | float | None = None, maximum: int | float | None = None,
) -> None:
    valid = _is_integer(value) if kind is int else isinstance(value, kind)
    if not valid or (kind is str and not value):
        violations.append(f"{path}<type>")
        return
    if minimum is not None and value < minimum:
        violations.append(f"{path}<range>")
    if maximum is not None and value > maximum:
        violations.append(f"{path}<range>")


def _validate_observation_values(
    observation: Mapping[str, Any], violations: list[str], *, observed_through: int,
) -> None:
    """Validate every allowlisted leaf; an allowlist without value schemas leaks."""

    _require_scalar(violations, observation.get("episode_id"), path="$.episode_id", kind=str)
    _require_scalar(
        violations, observation.get("observed_through_month"),
        path="$.observed_through_month", kind=int, minimum=0, maximum=48,
    )
    _require_scalar(violations, observation.get("state_month"), path="$.state_month", kind=int, minimum=0, maximum=48)
    _require_scalar(violations, observation.get("performance"), path="$.performance", kind=int, minimum=0, maximum=100)
    if observation.get("future_fields_omitted") is not True:
        violations.append("$.future_fields_omitted")

    scalar_objects: dict[str, dict[str, tuple[type, int | float | None, int | float | None]]] = {
        "organization": {
            "role": (str, None, None), "level": (int, 0, 100),
            "tenure_months": (int, 0, 48),
        },
        "relationships": {name: (int, 0, 100) for name in ("manager", "peers", "network")},
        "skills": {name: (int, 0, 100) for name in ("technical", "leadership", "communication")},
        "health": {name: (int, 0, 100) for name in ("energy", "stress")},
        "wealth": {
            "cash": (int, None, None), "income": (int, 0, None), "expense": (int, 0, None),
        },
    }
    for field, schema in scalar_objects.items():
        value = observation.get(field)
        if not isinstance(value, Mapping):
            continue
        for key, (kind, minimum, maximum) in schema.items():
            _require_scalar(
                violations, value.get(key), path=f"$.{field}.{key}", kind=kind,
                minimum=minimum, maximum=maximum,
            )

    event = observation.get("current_event")
    if isinstance(event, Mapping):
        for key in ("event_id", "kind", "summary"):
            _require_scalar(violations, event.get(key), path=f"$.current_event.{key}", kind=str)
        _require_scalar(
            violations, event.get("month"), path="$.current_event.month", kind=int,
            minimum=0, maximum=observed_through,
        )
        if event.get("observed") is not True:
            violations.append("$.current_event.observed")

    risks = observation.get("active_risks")
    if isinstance(risks, (list, tuple)):
        for index, risk in enumerate(risks):
            if not isinstance(risk, Mapping):
                continue
            for key in ("risk_id", "kind", "severity", "status", "source_ref"):
                _require_scalar(
                    violations, risk.get(key), path=f"$.active_risks[{index}].{key}", kind=str,
                )
            _require_scalar(
                violations, risk.get("month"), path=f"$.active_risks[{index}].month",
                kind=int, minimum=0, maximum=observed_through,
            )


def independent_reference_score(state: CareerState) -> float:
    score = (
        state.performance * 0.3
        + state.skills.technical * 0.15
        + state.skills.leadership * 0.1
        + state.relationships.manager * 0.1
        + state.relationships.network * 0.1
        + state.health.energy * 0.15
        + max(-50, min(150, state.wealth.cash / 20)) * 0.1
    )
    return round(score, 4)


def evaluate_score(state: CareerState, reported_score: float) -> dict[str, Any]:
    independent = independent_reference_score(state)
    return {
        "schema_version": "career-score-evaluation/v1",
        "reported_score": float(reported_score),
        "independent_score": independent,
        "match": abs(independent - float(reported_score)) < 1e-9,
        "official_score": False,
        "state_hash": state.state_hash(),
    }


def _normalized_key(value: Any) -> str:
    normalized = unicodedata.normalize("NFKC", str(value)).casefold()
    return "".join(character for character in normalized if character.isalnum() or character == "_")


def _decoded_json(value: str) -> Any:
    current: Any = value
    for _ in range(64):
        if not isinstance(current, str) or not current.lstrip().startswith(("{", "[", '"')):
            return current
        try:
            decoded = json.loads(current)
        except (TypeError, ValueError, json.JSONDecodeError):
            return current
        if decoded == current:
            return current
        current = decoded
    return current


def _walk(value: Any, *, path: str = "$", depth: int = 0) -> list[str]:
    violations: list[str] = []
    if depth > 64:
        return [f"{path}<depth_limit>"]
    if isinstance(value, Mapping):
        for key, child in value.items():
            child_path = f"{path}.{key}"
            normalized_key = _normalized_key(key)
            if normalized_key != "future_fields_omitted" and (
                normalized_key in _FUTURE_KEYS or any(token in normalized_key for token in _FUTURE_KEY_FRAGMENTS)
            ):
                violations.append(child_path)
            violations.extend(_walk(child, path=child_path, depth=depth + 1))
    elif isinstance(value, (list, tuple)):
        for index, child in enumerate(value):
            violations.extend(_walk(child, path=f"{path}[{index}]", depth=depth + 1))
    elif isinstance(value, str):
        decoded = _decoded_json(value)
        if decoded is not value and decoded != value:
            violations.extend(_walk(decoded, path=f"{path}<decoded>", depth=depth + 1))
    return violations


def evaluate_future_isolation(observation: Mapping[str, Any]) -> dict[str, Any]:
    violations = _walk(observation)
    if set(observation) != _OBSERVATION_KEYS:
        for key in sorted(set(observation) - _OBSERVATION_KEYS):
            violations.append(f"$.{key}<unknown>")
        for key in sorted(_OBSERVATION_KEYS - set(observation)):
            violations.append(f"$.{key}<missing>")
    if observation.get("schema_version") != "career-observation/v1":
        violations.append("$.schema_version")
    try:
        observed_through = int(observation.get("observed_through_month", -1))
        state_month = int(observation.get("state_month", -1))
    except (TypeError, ValueError):
        observed_through = state_month = -1
        violations.append("$.observed_through_month")
    if not 0 <= state_month <= observed_through <= 48:
        violations.append("$.observed_through_month")
    if not isinstance(observation.get("state_hash"), str) or _SHA256_RE.fullmatch(str(observation.get("state_hash"))) is None:
        violations.append("$.state_hash")

    for field, allowed in _OBJECT_KEYS.items():
        value = observation.get(field)
        if field == "current_event" and value is None:
            continue
        if not isinstance(value, Mapping):
            violations.append(f"$.{field}<type>")
            continue
        for key in sorted(set(value) - allowed):
            violations.append(f"$.{field}.{key}<unknown>")
        for key in sorted(allowed - set(value)):
            violations.append(f"$.{field}.{key}<missing>")
    risks = observation.get("active_risks")
    if not isinstance(risks, (list, tuple)):
        violations.append("$.active_risks<type>")
    else:
        for index, risk in enumerate(risks):
            if not isinstance(risk, Mapping):
                violations.append(f"$.active_risks[{index}]<type>")
                continue
            for key in sorted(set(risk) - _RISK_KEYS):
                violations.append(f"$.active_risks[{index}].{key}<unknown>")
            for key in sorted(_RISK_KEYS - set(risk)):
                violations.append(f"$.active_risks[{index}].{key}<missing>")
    actions = observation.get("legal_actions")
    if not isinstance(actions, (list, tuple)) or any(
        not isinstance(item, str) or not item for item in actions
    ):
        violations.append("$.legal_actions<type>")

    _validate_observation_values(
        observation, violations, observed_through=observed_through,
    )

    provenance = observation.get("field_provenance")
    if not isinstance(provenance, Mapping) or set(provenance) != _PROVENANCE_KEYS:
        violations.append("$.field_provenance<schema>")
    else:
        for field in sorted(_PROVENANCE_KEYS):
            if not _is_integer(provenance[field]):
                violations.append(f"$.field_provenance.{field}")
                continue
            try:
                source_month = int(provenance[field])
            except (TypeError, ValueError):
                violations.append(f"$.field_provenance.{field}")
                continue
            if not 0 <= source_month <= observed_through:
                violations.append(f"$.field_provenance.{field}")
        event_value = observation.get("current_event")
        if isinstance(event_value, Mapping):
            try:
                if int(event_value.get("month", -1)) != int(provenance["current_event"]):
                    violations.append("$.field_provenance.current_event")
            except (TypeError, ValueError):
                violations.append("$.field_provenance.current_event")

    event = observation.get("current_event")
    if isinstance(event, Mapping) and int(event.get("month", -1)) > observed_through:
        violations.append("$.current_event.month")
    def temporal_walk(value: Any, path: str = "$", depth: int = 0) -> None:
        if depth > 64:
            violations.append(f"{path}<depth_limit>")
            return
        if isinstance(value, Mapping):
            for key, child in value.items():
                child_path = f"{path}.{key}"
                if _normalized_key(key) in {
                    "month", "source_month", "effective_month", "event_month",
                    "available_month", "period", "as_of_month",
                }:
                    try:
                        if int(child) > observed_through:
                            violations.append(child_path)
                    except (TypeError, ValueError):
                        violations.append(child_path)
                temporal_walk(child, child_path, depth + 1)
        elif isinstance(value, (list, tuple)):
            for index, child in enumerate(value):
                temporal_walk(child, f"{path}[{index}]", depth + 1)
        elif isinstance(value, str):
            decoded = _decoded_json(value)
            if decoded is not value and decoded != value:
                temporal_walk(decoded, f"{path}<decoded>", depth + 1)
    temporal_walk(observation)
    return {
        "schema_version": "career-future-isolation-evaluation/v1",
        "pass": not violations,
        "violation_count": len(violations),
        "violation_paths": sorted(set(violations)),
        "observation_hash": content_hash(observation),
    }


def evaluate_receipt_chain(
    receipts: Sequence[Mapping[str, Any]], *, expected_months: int = 48,
    runtime_receipts: Sequence[Mapping[str, Any]] | None = None,
    runtime_receipts_verified: bool = False,
    runtime_id_coverage: Sequence[Mapping[str, Any]] | None = None,
    require_official: bool = False,
) -> dict[str, Any]:
    """Verify the complete, ordered DoF receipt chain.

    A prefix is useful for diagnostics but is not a completed Career episode.
    The default therefore requires exactly the 48-month production horizon;
    callers that need a bounded prefix must opt into a smaller horizon and the
    result remains explicitly non-terminal in the returned metadata. The
    structural ``pass`` result is intentionally separate from ``complete_dof``:
    production completeness also requires explicitly supplied, cryptographically
    verified runtime readbacks bound to every domain receipt and, when requested,
    one distinct official receipt for every month. Local database rows are
    reported as ID coverage only; they never satisfy the verified-readback gate.
    """

    errors: list[str] = []
    production_errors: list[str] = []
    previous = None
    months: list[int] = []
    receipt_ids: set[str] = set()
    idempotency_keys: set[str] = set()
    official_receipt_ids: set[str] = set()
    episode_id: str | None = None
    workspace_id: str | None = None
    core_run_id: str | None = None
    simulator_version: str | None = None
    sha256_fields = (
        "action_hash", "previous_state_hash", "state_hash", "request_hash",
    )
    try:
        expected_months = int(expected_months)
    except (TypeError, ValueError):
        expected_months = 48
        errors.append("expected_months is invalid")
    if expected_months <= 0 or expected_months > 48:
        errors.append("expected_months must be between 1 and 48")
        expected_months = 48

    for index, item in enumerate(receipts, start=1):
        if not isinstance(item, Mapping):
            errors.append(f"receipt {index} is not a mapping")
            continue
        try:
            month = int(item["month"])
            item_episode_id = item["episode_id"]
            item_workspace_id = item["workspace_id"]
            item_core_run_id = item["core_run_id"]
            item_idempotency_key = item["idempotency_key"]
            item_simulator_version = item["simulator_version"]
            item_acceptance_kind = item["acceptance_kind"]
            item_event_ref = item["event_ref"]
            state_hash = str(item["state_hash"])
            previous_state_hash = str(item["previous_state_hash"])
        except (KeyError, TypeError, ValueError):
            errors.append(f"receipt {index} is missing chain fields")
            continue
        for field, value in (
            ("episode_id", item_episode_id),
            ("workspace_id", item_workspace_id),
            ("core_run_id", item_core_run_id),
            ("idempotency_key", item_idempotency_key),
            ("simulator_version", item_simulator_version),
            ("acceptance_kind", item_acceptance_kind),
            ("event_ref", item_event_ref),
        ):
            if not isinstance(value, str) or not value:
                errors.append(f"month {month} {field} is missing")
        if episode_id is None and isinstance(item_episode_id, str):
            episode_id = item_episode_id
        if workspace_id is None and isinstance(item_workspace_id, str):
            workspace_id = item_workspace_id
        if core_run_id is None and isinstance(item_core_run_id, str):
            core_run_id = item_core_run_id
        if simulator_version is None and isinstance(item_simulator_version, str):
            simulator_version = item_simulator_version
        if (
            item_episode_id != episode_id
            or item_workspace_id != workspace_id
            or item_core_run_id != core_run_id
            or item_simulator_version != simulator_version
        ):
            errors.append(f"month {month} episode/workspace/run/simulator binding mismatch")
        months.append(month)
        if previous is not None and previous_state_hash != previous:
            errors.append(f"month {month} previous_state_hash mismatch")
        if not re.fullmatch(r"[0-9a-f]{64}", state_hash):
            errors.append(f"month {month} state_hash is not sha256")
        if not re.fullmatch(r"[0-9a-f]{64}", previous_state_hash):
            errors.append(f"month {month} previous_state_hash is not sha256")
        for field in sha256_fields[:1] + sha256_fields[3:]:
            value = item.get(field)
            if not isinstance(value, str) or re.fullmatch(r"[0-9a-f]{64}", value) is None:
                errors.append(f"month {month} {field} is not sha256")
        if isinstance(item_idempotency_key, str):
            if item_idempotency_key in idempotency_keys:
                errors.append(f"month {month} idempotency_key is duplicated")
            else:
                idempotency_keys.add(item_idempotency_key)
        evidence_refs = item.get("evidence_refs")
        if (
            not isinstance(evidence_refs, (list, tuple))
            or not isinstance(item_core_run_id, str)
            or f"run:{item_core_run_id}" not in evidence_refs
        ):
            errors.append(f"month {month} runtime/run evidence binding is missing")
        receipt_id = item.get("receipt_id")
        if not isinstance(receipt_id, str) or not receipt_id:
            errors.append(f"month {month} receipt_id is missing")
        elif receipt_id in receipt_ids:
            errors.append(f"month {month} receipt_id is duplicated")
        else:
            receipt_ids.add(receipt_id)
        if item_acceptance_kind == "official_target":
            official_receipt_id = item.get("official_receipt_id")
            if not isinstance(official_receipt_id, str) or not official_receipt_id:
                errors.append(f"month {month} official_receipt_id is missing")
            elif official_receipt_id in official_receipt_ids:
                errors.append(f"month {month} official_receipt_id is duplicated")
            else:
                official_receipt_ids.add(official_receipt_id)
        elif require_official:
            errors.append(f"month {month} is not an official acceptance receipt")
        previous = state_hash
    if len(receipts) != expected_months:
        errors.append(f"receipt count is {len(receipts)}, expected {expected_months}")
    if months != list(range(1, expected_months + 1)):
        errors.append(f"months are not contiguous from 1 to {expected_months}")

    coverage_months: list[int] = []
    coverage_ids: set[str] = set()
    coverage_errors: list[str] = []
    if runtime_id_coverage is not None:
        if not isinstance(runtime_id_coverage, Sequence) or isinstance(runtime_id_coverage, (str, bytes)):
            coverage_errors.append("runtime ID coverage is not a sequence")
        else:
            for index, item in enumerate(runtime_id_coverage, start=1):
                if not isinstance(item, Mapping):
                    coverage_errors.append(f"runtime ID coverage {index} is not a mapping")
                    continue
                runtime_id = item.get("receipt_id")
                runtime_month = item.get("month")
                if (
                    not isinstance(runtime_id, str)
                    or not runtime_id
                    or not isinstance(runtime_month, int)
                    or isinstance(runtime_month, bool)
                ):
                    coverage_errors.append(f"runtime ID coverage {index} is incomplete")
                    continue
                if runtime_id in coverage_ids or runtime_month in coverage_months:
                    coverage_errors.append(f"runtime ID coverage {index} is duplicated")
                coverage_ids.add(runtime_id)
                coverage_months.append(runtime_month)

    runtime_by_month: dict[int, Mapping[str, Any]] = {}
    runtime_ready = runtime_receipts_verified is True
    if runtime_receipts_verified is not True:
        production_errors.append("verified runtime receipt readbacks were not supplied")
    elif runtime_receipts is None:
        runtime_ready = False
        production_errors.append("verified runtime receipt readbacks were not supplied")
    elif not isinstance(runtime_receipts, Sequence) or isinstance(runtime_receipts, (str, bytes)):
        runtime_ready = False
        production_errors.append("verified runtime receipt readbacks are not a sequence")
    else:
        runtime_ids: set[str] = set()
        for index, runtime in enumerate(runtime_receipts, start=1):
            if not isinstance(runtime, Mapping):
                runtime_ready = False
                production_errors.append(f"runtime receipt {index} is not a mapping")
                continue
            runtime_id = runtime.get("receipt_id")
            runtime_month = runtime.get("month")
            if (
                not isinstance(runtime_id, str)
                or not runtime_id
                or not isinstance(runtime_month, int)
                or isinstance(runtime_month, bool)
            ):
                runtime_ready = False
                production_errors.append(f"runtime receipt {index} binding is incomplete")
                continue
            if runtime_id in runtime_ids or runtime_month in runtime_by_month:
                runtime_ready = False
                production_errors.append(f"runtime receipt {index} is duplicated")
            runtime_ids.add(runtime_id)
            runtime_by_month[runtime_month] = runtime
        if len(runtime_receipts) != expected_months:
            runtime_ready = False
            production_errors.append(
                f"runtime receipt count is {len(runtime_receipts)}, expected {expected_months}"
            )
        for month in range(1, expected_months + 1):
            runtime = runtime_by_month.get(month)
            domain = next((item for item in receipts if item.get("month") == month), None)
            if runtime is None:
                runtime_ready = False
                production_errors.append(f"runtime receipt for month {month} is missing")
                continue
            verification = runtime.get("verification")
            verification_hash = verification.get("verification_receipt_hash") if isinstance(verification, Mapping) else None
            if (
                runtime.get("episode_id") != episode_id
                or runtime.get("workspace_id") != workspace_id
                or runtime.get("run_id") != core_run_id
                or runtime.get("status") != "completed"
                or runtime.get("acceptance_kind") != (domain or {}).get("acceptance_kind")
                or runtime.get("domain_receipt_id") != (domain or {}).get("receipt_id")
                or runtime.get("idempotency_key") != (domain or {}).get("idempotency_key")
                or runtime.get("simulator_version") != (domain or {}).get("simulator_version")
                or (
                    (domain or {}).get("acceptance_kind") == "official_target"
                    and runtime.get("official_receipt_id") != (domain or {}).get("official_receipt_id")
                )
                or runtime.get("readback_ok") is not True
                or not isinstance(verification, Mapping)
                or verification.get("verified") is not True
                or verification.get("revocation_checked") is not True
                or not isinstance(verification_hash, str)
                or re.fullmatch(r"[0-9a-f]{64}", verification_hash) is None
            ):
                runtime_ready = False
                production_errors.append(f"runtime receipt for month {month} is not a verified full binding")

    coverage_complete = (
        not coverage_errors
        and len(coverage_ids) == expected_months
        and sorted(coverage_months) == list(range(1, expected_months + 1))
    )

    official_ready = not require_official or (
        len(official_receipt_ids) == expected_months
        and simulator_version is not None
        and not simulator_version.startswith("career-reference-simulator/")
    )
    if require_official and not official_ready:
        production_errors.append("official receipt bindings are incomplete")
    complete_dof = not errors and runtime_ready and official_ready
    return {
        "schema_version": "career-receipt-chain-evaluation/v1",
        "pass": not errors,
        "receipt_count": len(receipts),
        "expected_months": expected_months,
        "complete_horizon": len(receipts) == expected_months and months == list(range(1, expected_months + 1)),
        "complete_dof": complete_dof,
        "production_errors": production_errors,
        "runtime_id_coverage": {
            "count": len(coverage_ids),
            "months": sorted(coverage_months),
            "complete": coverage_complete,
            "errors": coverage_errors,
        },
        "episode_id": episode_id,
        "workspace_id": workspace_id,
        "core_run_id": core_run_id,
        "simulator_version": simulator_version,
        "errors": errors,
        "terminal_state_hash": previous,
    }


def create_score_evaluator():
    return evaluate_score


def create_leakage_evaluator():
    return evaluate_future_isolation
