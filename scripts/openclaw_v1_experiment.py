#!/usr/bin/env python3
"""Non-mutating tombstone for the historical v1 OpenClaw experiment.

The 2026-06 receipt remains in ``outputs/V1_OPENCLAW_EXPERIMENT.md`` as
HISTORICAL_EXPERIMENT_EVIDENCE. This command performs no filesystem reads,
runtime probes, database access, report writes, or ledger mutations. Current
execution and evidence must use the governed Agent Gateway path.
"""

from __future__ import annotations

import argparse
import json


HISTORICAL_REPORT = "outputs/V1_OPENCLAW_EXPERIMENT.md"
CURRENT_EXECUTION = "agentops workflow hermes-openclaw-loop"


def tombstone_receipt() -> dict[str, object]:
    """Return static provenance; this legacy path can never call a live runtime."""
    return {
        "ok": True,
        "operation": "openclaw_v1_experiment_tombstone",
        "classification": "HISTORICAL_EXPERIMENT_EVIDENCE",
        "status": "legacy_live_probe_disabled_use_governed_agent_gateway",
        "historical_report": HISTORICAL_REPORT,
        "current_execution": CURRENT_EXECUTION,
        "read_only": True,
        "filesystem_read": False,
        "ledger_mutated": False,
        "report_written": False,
        "live_execution_performed": False,
    }


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="Print the non-mutating tombstone for the historical v1 OpenClaw experiment."
    )
    parser.add_argument(
        "--skip-live-probe",
        action="store_true",
        help="Deprecated compatibility flag; live probing is permanently disabled.",
    )
    parser.parse_args(argv)
    print(json.dumps(tombstone_receipt(), ensure_ascii=False, indent=2, sort_keys=True))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
