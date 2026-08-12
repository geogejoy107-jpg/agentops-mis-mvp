"""Explicitly non-official test/reference fixtures."""

from __future__ import annotations

from .models import CareerProfile
from .models import content_hash

REFERENCE_RUNTIME_POLICY_HASH = content_hash({"policy": "career-reference-runtime/v1"})


class FakeMisCorePort:
    """In-memory Core contract fake for tests only; never used by production entrypoints."""

    def __init__(self):
        self.events = {}
        self.reviews = {}

    def read_authority(self, kind, reference, *, workspace_id):
        value = {"kind": kind, "id": reference, "workspace_id": workspace_id, "status": "active", "readback_ok": True}
        if kind == "task":
            value["project_id"] = "project:career"
        elif kind == "plan":
            value.update({"project_id": "project:career", "task_id": "task:career"})
        elif kind == "run":
            value.update({
                "project_id": "project:career", "task_id": "task:career",
                "plan_id": "plan:career", "identity_id": "identity:operator",
            })
        if kind == "approval":
            value.update({"status": "approved", "action_hash": "", "prepared_action_id": "prepared_action:test"})
        return value

    def authorize(self, **kwargs):
        return {"decision": "allow", "readback_ok": True}

    def read_runtime_receipt(
        self, receipt_id, *, run_id, workspace_id, month, request_hash,
        provider, model, policy_hash,
    ):
        proof = content_hash({"receipt_id": receipt_id, "request_hash": request_hash})
        if receipt_id.startswith("runtime:none:"):
            calls, cost = 0, 0.0
        else:
            calls, cost = 1, 0.01
        return {
            "receipt_id": receipt_id, "run_id": run_id, "workspace_id": workspace_id,
            "month": month, "status": "completed", "signature_verified": True,
            "readback_ok": True, "trust_status": "trusted", "revocation_checked": True,
            "revoked": False, "request_hash": request_hash, "provider": provider,
            "model": model, "policy_hash": policy_hash, "receipt_hash": proof,
            "signed_payload_hash": proof, "verified_payload_hash": proof,
            "model_calls": calls, "cost_usd": cost,
        }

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
        return {"verified": False, "signature_verified": False, "binding_hash": None, "receipt_status": "untrusted_test_double", "revoked": False, "readback_ok": True}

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
        runtime_provider="none",
        runtime_model="none",
        runtime_policy_hash=REFERENCE_RUNTIME_POLICY_HASH,
    )


def create_reference_fixture():
    return reference_profile
