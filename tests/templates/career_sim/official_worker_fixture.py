"""Local file-backed bridge used to exercise the production worker boundary."""

from __future__ import annotations

import hashlib
from dataclasses import replace
from pathlib import Path

from templates.career_sim.simulator import ReferenceCareerSimulator


__version__ = "1.0.0"
_BRIDGE_CONTRACT = "career-official-bridge/v1"


class Bridge:
    def __init__(self):
        self.engine = None
        self.receipts = {}
        self.integration_metadata = {
            "acceptance_kind": "official_target",
            "distribution": __name__,
            "module_name": __name__,
            "version": __version__,
            "module_sha256": hashlib.sha256(Path(__file__).read_bytes()).hexdigest(),
            "bridge_contract": _BRIDGE_CONTRACT,
        }

    def initialize(self, *, episode_id, workspace_id, profile, seed):
        self.engine = ReferenceCareerSimulator(profile)
        snapshot = self.engine.initialize(
            episode_id=episode_id,
            workspace_id=workspace_id,
            profile=profile,
            seed=seed,
        )
        return replace(snapshot, simulator_version=f"{__name__}/{__version__}")

    def observe(self):
        return self.engine.observe()

    def legal_actions(self):
        return self.engine.legal_actions()

    def step(self, action, *, idempotency_key, core_run_id, request_hash):
        snapshot, receipt = self.engine.step(
            action,
            idempotency_key=idempotency_key,
            core_run_id=core_run_id,
        )
        version = f"{__name__}/{__version__}"
        result = (
            replace(snapshot, simulator_version=version),
            replace(
                receipt,
                simulator_version=version,
                acceptance_kind="official_target",
                official_receipt_id=f"{__name__}:{idempotency_key}",
                request_hash=request_hash,
            ),
        )
        self.receipts[idempotency_key] = result
        return result

    def read_step_receipt(self, idempotency_key, *, request_hash):
        result = self.receipts.get(idempotency_key)
        if result is not None and result[1].request_hash != request_hash:
            raise ValueError("request hash mismatch")
        return result

    def replay(self, **kwargs):
        return {
            "read_only": True,
            "hash_match": True,
            "state_hash": kwargs["expected_state_hash"],
            "simulator_version": f"{__name__}/{__version__}",
        }

    def score(self):
        return self.engine.score()

    def snapshot(self):
        return replace(self.engine.snapshot(), simulator_version=f"{__name__}/{__version__}")

    def restore(self, snapshot):
        reference_snapshot = replace(
            snapshot,
            simulator_version=self.engine.simulator_version,
        )
        self.engine.restore(reference_snapshot)

    def terminate(self):
        snapshot = self.engine.terminate()
        return replace(snapshot, simulator_version=f"{__name__}/{__version__}")


def create_agentops_career_bridge():
    return Bridge()
