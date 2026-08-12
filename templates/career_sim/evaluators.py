"""Independent reference score, replay and leakage evaluators."""

from __future__ import annotations

import json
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
    observed_through = int(observation.get("observed_through_month", -1))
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
                if _normalized_key(key) in {"month", "effective_month", "event_month", "available_month"}:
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
    if observation.get("future_fields_omitted") is not True:
        violations.append("$.future_fields_omitted")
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
