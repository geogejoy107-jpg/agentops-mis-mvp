"""Explicitly non-official test/reference fixtures."""

from __future__ import annotations

from template_runtime.protocols import OutboxRecord

from .models import CareerProfile
from .models import content_hash

REFERENCE_RUNTIME_POLICY_HASH = content_hash({"policy": "career-reference-runtime/v1"})
REFERENCE_PROFILE_ID = "career_reference_v1"


class FakeMisCorePort:
    """In-memory Core contract fake for tests only; never used by production entrypoints."""

    def __init__(self, *, receipt_signer=None):
        self.events = {}
        self.reviews = {}
        self.outbox = {}
        self.receipt_signer = receipt_signer

    def _receipt(self, payload, purpose):
        if self.receipt_signer is None:
            return {"payload": dict(payload), "proof": {}}
        return self.receipt_signer(dict(payload), purpose)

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
        return self._receipt(value, "career.core.authority")

    def authorize(self, **kwargs):
        return self._receipt({**kwargs, "decision": "allow", "readback_ok": True}, "career.core.authorization")

    def read_runtime_receipt(
        self, receipt_id, *, run_id, workspace_id, month, request_hash,
        provider, model, policy_hash,
    ):
        proof = content_hash({"receipt_id": receipt_id, "request_hash": request_hash})
        if receipt_id.startswith("runtime:none:"):
            calls, cost = 0, 0.0
        else:
            calls, cost = 1, 0.01
        return self._receipt({
            "receipt_id": receipt_id, "run_id": run_id, "workspace_id": workspace_id,
            "month": month, "status": "completed", "readback_ok": True,
            "request_hash": request_hash, "provider": provider,
            "model": model, "policy_hash": policy_hash, "receipt_hash": proof,
            "model_calls": calls, "cost_usd": cost,
        }, "career.runtime.receipt")

    def append_in_transaction(self, event):
        key = str(event["idempotency_key"])
        record = self.outbox.get(key)
        if record is None:
            record = OutboxRecord(
                outbox_id="outbox:" + content_hash(event)[:24],
                workspace_id=str(event["workspace_id"]), template_id=str(event["template_id"]),
                event_id=str(event["event_id"]), event_type=str(event["event_type"]),
                schema_version=str(event["schema_version"]), idempotency_key=key,
                correlation_id=str(event["correlation_id"]), sequence=int(event["sequence"]),
                payload_hash=content_hash(event["payload"]), status="pending", attempts=0,
                next_attempt_at=None,
            )
            self.outbox[key] = record
        return record

    def claim(self, consumer_id, limit):
        return tuple(self.outbox.values())[:limit]

    def acknowledge(self, outbox_id, delivery_receipt_hash):
        return None

    def fail(self, outbox_id, error_code, retryable):
        return None

    def replay(self, outbox_id, idempotency_key):
        return self.outbox[idempotency_key]

    def dead_letter(self, outbox_id, reason):
        return None

    def propose_memory(self, candidate, *, idempotency_key):
        review_id = "memory_review:" + idempotency_key[-24:]
        self.reviews.setdefault(review_id, {
            "kind": "memory_review", "id": review_id, **dict(candidate),
            "source_refs_hash": content_hash(candidate["source_refs"]),
            "authority": "mis_core", "audit_id": "audit:" + content_hash(review_id)[:24],
            "readback_ok": True,
        })
        return {"review_id": review_id}

    def read_memory_review(self, review_id, *, expected):
        envelope = self._receipt(self.reviews.get(review_id, {}), "career.core.memory_review")
        return {
            **envelope,
            "receipt_hash": content_hash({"payload": envelope["payload"], "proof": envelope["proof"]}),
        }

    def read_official_receipt(self, receipt_id, *, expected):
        return {"verified": False, "signature_verified": False, "binding_hash": None, "receipt_status": "untrusted_test_double", "revoked": False, "readback_ok": True}

    def read_official_acceptance_terminal(self, receipt_id, *, expected):
        return {
            "receipt_id": receipt_id, "verified": False,
            "signature_verified": False, "binding_hash": None,
            "receipt_status": "untrusted_test_double", "revoked": False,
            "readback_ok": True,
        }

    def prepare_action(self, action, *, idempotency_key):
        payload = {
            "prepared_action_id": "prepared_action:" + idempotency_key[-24:],
            "approval_id": None,
            "runtime_receipt_id": "runtime:none:" + idempotency_key[-24:],
            "action_hash": action["action_hash"],
            "readback_ok": True,
            "workspace_id": action["workspace_id"], "episode_id": action["episode_id"],
            "month": action["month"], "run_id": action["run_id"],
            "idempotency_key": idempotency_key, "request_hash": content_hash(action),
        }
        return self._receipt(payload, "career.core.prepared_action")


def reference_profile() -> CareerProfile:
    return CareerProfile(
        profile_id=REFERENCE_PROFILE_ID,
        version="1.0.0",
        simulator_mode="reference",
        simulator_version="career-reference-simulator/1.0.0",
        runtime_provider="none",
        runtime_model="none",
        runtime_policy_hash=REFERENCE_RUNTIME_POLICY_HASH,
    )


def create_reference_fixture():
    return reference_profile
