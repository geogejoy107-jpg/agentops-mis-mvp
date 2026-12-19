"""Quant CLI declarations and dispatcher over the same governed API path."""

from __future__ import annotations

from typing import Any, Callable, Mapping, Sequence

from .models import QuantContractError


COMMAND_OPERATIONS = {
    "data-import": "actions.data-import",
    "snapshot": "actions.snapshot",
    "research": "actions.research",
    "portfolio": "actions.portfolio",
    "risk-check": "actions.risk-check",
    "backtest": "actions.backtest",
    "resume": "actions.resume",
    "report": "actions.report",
    "receipt": "receipts.list",
    "health": "health.read",
}


def register_cli_commands() -> tuple[Mapping[str, Any], ...]:
    return tuple(
        {
            "command": f"agentops template quant-research {command}",
            "api_operation": operation,
            "machine_readable": True,
            "broker_order_execution": "deny",
        }
        for command, operation in COMMAND_OPERATIONS.items()
    )


def execute_cli(
    argv: Sequence[str],
    arguments: Mapping[str, Any],
    *,
    invoke_api: Callable[[str, Mapping[str, Any]], Mapping[str, Any]],
) -> Mapping[str, Any]:
    tokens = tuple(argv)
    prefix = ("agentops", "template", "quant-research")
    if tokens[:3] != prefix or len(tokens) != 4 or tokens[3] not in COMMAND_OPERATIONS:
        raise QuantContractError("invalid Quant CLI command")
    if arguments.get("broker_order_execution", "deny") != "deny":
        raise QuantContractError("broker order execution must remain denied")
    return invoke_api(COMMAND_OPERATIONS[tokens[3]], dict(arguments))
