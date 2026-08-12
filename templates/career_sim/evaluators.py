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


def evaluate_receipt_chain(receipts: Sequence[Mapping[str, Any]]) -> dict[str, Any]:
    errors = []
    previous = None
    months = []
    for item in receipts:
        month = int(item["month"])
        months.append(month)
        if previous is not None and item["previous_state_hash"] != previous:
            errors.append(f"month {month} previous_state_hash mismatch")
        previous = item["state_hash"]
    if months != list(range(1, len(months) + 1)):
        errors.append("months are not contiguous from 1")
    return {
        "schema_version": "career-receipt-chain-evaluation/v1",
        "pass": not errors,
        "receipt_count": len(receipts),
        "errors": errors,
        "terminal_state_hash": previous,
    }


def create_score_evaluator():
    return evaluate_score


def create_leakage_evaluator():
    return evaluate_future_isolation
