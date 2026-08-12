"""Explicitly non-official test/reference fixtures."""

from __future__ import annotations

from .models import CareerProfile
from .models import content_hash


class FakeMisCorePort:
    """In-memory Core contract fake for tests only; never used by production entrypoints."""

    def __init__(self):
        self.events = {}
        self.reviews = {}

    def read_authority(self, kind, reference, *, workspace_id):
        value = {"kind": kind, "id": reference, "workspace_id": workspace_id, "status": "active", "readback_ok": True}
        if kind == "approval":
            value.update({"status": "approved", "action_hash": "", "prepared_action_id": "prepared_action:test"})
        return value

    def authorize(self, **kwargs):
        return {"decision": "allow", "readback_ok": True}

    def read_runtime_receipt(self, receipt_id, *, run_id, workspace_id, month):
        if receipt_id.startswith("runtime:none:"):
            return {"receipt_id": receipt_id, "run_id": run_id, "workspace_id": workspace_id, "month": month, "status": "completed", "signature_verified": True, "model_calls": 0, "cost_usd": 0.0}
        return {"receipt_id": receipt_id, "run_id": run_id, "workspace_id": workspace_id, "month": month, "status": "completed", "signature_verified": True, "model_calls": 1, "cost_usd": 0.01}

    def append_domain_event(self, event, *, idempotency_key):
        event_id = "event:" + idempotency_key.replace(":", "_")
        self.events.setdefault(event_id, {"event_id": event_id, "idempotency_key": idempotency_key, "payload": dict(event), "status": "delivered", "readback_ok": True})
        return {"event_id": event_id}

    def read_domain_event(self, event_id, *, idempotency_key):
        return self.events.get(event_id, {})

    def propose_memory(self, candidate, *, idempotency_key):
        review_id = "memory_review:" + idempotency_key[-24:]
        self.reviews.setdefault(review_id, {"kind": "memory_review", "id": review_id, **dict(candidate), "readback_ok": True})
        return {"review_id": review_id}

    def read_memory_review(self, review_id):
        return self.reviews.get(review_id, {})

    def verify_official_receipt(self, receipt, *, expected):
        return {"verified": True, "signature_verified": True, "binding_hash": content_hash(expected), "receipt_status": "final", "revoked": False, "readback_ok": True}

    def prepare_action(self, action, *, idempotency_key):
        return {
            "prepared_action_id": "prepared_action:" + idempotency_key[-24:],
            "approval_id": None,
            "runtime_receipt_id": "runtime:none:" + idempotency_key[-24:],
            "action_hash": action["action_hash"],
            "readback_ok": True,
        }


def reference_profile() -> CareerProfile:
    return CareerProfile(
        profile_id="bdci_2026_career",
        version="1.0.0",
        simulator_mode="reference",
        simulator_version="career-reference-simulator/1.0.0",
    )


def create_reference_fixture():
    return reference_profile
