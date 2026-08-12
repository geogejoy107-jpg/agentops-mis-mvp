from __future__ import annotations

import sqlite3
import unittest

from template_runtime.contracts import validate_event_envelope
from template_runtime.outbox import CoreTransactionalOutboxAdapter
from template_runtime.platform import TemplatePlatformError, TemplatePlatformService
from template_runtime.protocols import TransactionalOutboxPort


def event(suffix: str = "1") -> dict:
    return validate_event_envelope(
        {
            "event_id": f"event_{suffix}",
            "event_type": "research_lab.checkpoint.persisted",
            "schema_version": "template-event/v1",
            "workspace_id": "ws_1",
            "project_id": "project_1",
            "template_id": "research_lab",
            "profile_id": None,
            "task_id": "task_1",
            "run_id": "run_1",
            "actor": {"type": "agent", "id": "agent_1"},
            "occurred_at": "2026-08-12T00:00:00Z",
            "idempotency_key": f"event_key_{suffix}",
            "correlation_id": "correlation_1",
            "sequence": int(suffix),
            "payload": {"checkpoint_ref": "artifact:checkpoint_1"},
            "evidence_refs": ["run:run_1"],
        }
    )


class OutboxAdapterTests(unittest.TestCase):
    def setUp(self) -> None:
        self.conn = sqlite3.connect(":memory:")
        self.service = TemplatePlatformService(self.conn)
        self.service.initialize()
        self.adapter = CoreTransactionalOutboxAdapter(self.service)

    def tearDown(self) -> None:
        self.conn.close()

    def test_frozen_port_and_caller_transaction_rollback(self) -> None:
        self.assertIsInstance(self.adapter, TransactionalOutboxPort)
        self.conn.execute("BEGIN")
        record = self.adapter.append_in_transaction(event())
        self.assertEqual(record.status, "pending")
        self.conn.rollback()
        self.assertEqual(
            self.conn.execute("SELECT COUNT(*) FROM template_outbox_v1").fetchone()[0],
            0,
        )

    def test_claim_ack_fail_dead_letter_and_replay(self) -> None:
        with self.conn:
            first = self.adapter.append_in_transaction(event("1"))
            second = self.adapter.append_in_transaction(event("2"))
        claimed = self.adapter.claim("consumer_1", 2)
        self.assertEqual(len(claimed), 2)
        self.adapter.acknowledge(first.outbox_id, "a" * 64, "consumer_1")
        self.adapter.fail(second.outbox_id, "schema_invalid", False, "consumer_1")
        self.assertEqual(self.service.get_outbox(second.outbox_id)["status"], "dead_letter")
        replayed = self.adapter.replay(second.outbox_id, "replay_key")
        self.assertEqual(replayed.status, "pending")

    def test_lease_owner_expiry_reclaim_and_restart_are_fail_closed(self) -> None:
        with self.conn:
            record = self.adapter.append_in_transaction(event("3"))
        self.assertEqual(len(self.service.claim_outbox("consumer_a", lease_seconds=60)), 1)
        with self.assertRaises(TemplatePlatformError):
            self.service.acknowledge_outbox(record.outbox_id, "b" * 64, consumer_id="consumer_b")
        self.conn.execute(
            "UPDATE template_outbox_v1 SET lease_until='2000-01-01T00:00:00Z' WHERE outbox_id=?",
            (record.outbox_id,),
        )
        with self.assertRaises(TemplatePlatformError):
            self.service.fail_outbox(record.outbox_id, consumer_id="consumer_a", retryable=True, reason="late")
        restarted = TemplatePlatformService(self.conn)
        restarted.initialize()
        reclaimed = restarted.claim_outbox("consumer_b", lease_seconds=60)
        self.assertEqual([item["outbox_id"] for item in reclaimed], [record.outbox_id])
        restarted.acknowledge_outbox(record.outbox_id, "c" * 64, consumer_id="consumer_b")
        self.assertEqual(restarted.get_outbox(record.outbox_id)["status"], "delivered")


if __name__ == "__main__":
    unittest.main()
