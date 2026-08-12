"""MIS Core-owned implementation surface for the frozen outbox port."""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from typing import Any

from .platform import TemplatePlatformService
from .protocols import OutboxRecord


class CoreTransactionalOutboxAdapter:
    """Expose the shared Core table without creating domain-owned outboxes."""

    def __init__(self, service: TemplatePlatformService) -> None:
        self.service = service

    def append_in_transaction(self, event: Mapping[str, Any]) -> OutboxRecord:
        # Intentionally no context manager/commit: the caller's business write
        # and this insert share the existing SQLite transaction.
        return self._record(self.service._append_event_from_envelope(event))

    def claim(self, consumer_id: str, limit: int) -> Sequence[OutboxRecord]:
        return tuple(
            self._record(item)
            for item in self.service.claim_outbox(consumer_id, limit)
        )

    def acknowledge(
        self, outbox_id: str, delivery_receipt_hash: str, consumer_id: str
    ) -> None:
        self.service.acknowledge_outbox(
            outbox_id, delivery_receipt_hash, consumer_id=consumer_id
        )

    def fail(
        self, outbox_id: str, error_code: str, retryable: bool, consumer_id: str
    ) -> None:
        self.service.fail_outbox(
            outbox_id,
            consumer_id=consumer_id,
            retryable=retryable,
            reason=str(error_code)[:500],
        )

    def replay(self, outbox_id: str, idempotency_key: str) -> OutboxRecord:
        return self._record(
            self.service.replay_dead_letter(outbox_id, idempotency_key)
        )

    def dead_letter(self, outbox_id: str, reason: str, consumer_id: str) -> None:
        self.service.fail_outbox(
            outbox_id,
            consumer_id=consumer_id,
            retryable=False,
            reason=reason[:500],
        )

    @staticmethod
    def _record(value: Mapping[str, Any]) -> OutboxRecord:
        event = value.get("event") or {}
        return OutboxRecord(
            outbox_id=str(value["outbox_id"]),
            workspace_id=str(value["workspace_id"]),
            template_id=str(value["template_id"]),
            event_id=str(value["event_id"]),
            event_type=str(value["event_type"]),
            schema_version=str(value["schema_version"]),
            idempotency_key=str(value["idempotency_key"]),
            correlation_id=str(value["correlation_id"]),
            sequence=int(value["sequence"]),
            payload_hash=str(value["payload_hash"]),
            status=str(value["status"]),
            attempts=int(value["attempts"]),
            next_attempt_at=value.get("next_attempt_at"),
        )


__all__ = ["CoreTransactionalOutboxAdapter"]
