"""Fail-closed restart reconciliation for governed local executions.

The coordinator never creates a process, replays a launch contract, sends a
signal, or invents terminal evidence.  It only quarantines work that provably
never crossed the release boundary and reclaims an exact live target identity.
"""

from __future__ import annotations

import os
import time
from collections.abc import Callable, Mapping
from datetime import datetime, timedelta, timezone
from typing import Any

from .contracts import CoreRefs, ResearchError, canonical_hash
from .executors import ExecutionAuthorityPort, LocalProcessIdentity, local_process_identity


class LocalExecutionRecoveryCoordinator:
    """Bounded, no-replay recovery coordinator for one Core authority."""

    def __init__(
        self,
        authority: ExecutionAuthorityPort,
        *,
        identity_probe: Callable[[int], LocalProcessIdentity] = local_process_identity,
        lease_seconds: int = 60,
    ) -> None:
        if not isinstance(lease_seconds, int) or isinstance(lease_seconds, bool) or lease_seconds < 10:
            raise ValueError("local recovery lease must be at least ten seconds")
        self._authority = authority
        self._identity_probe = identity_probe
        self._lease_seconds = lease_seconds

    def reconcile_startup(self, *, limit: int = 64) -> Mapping[str, Any]:
        candidates = self._authority.list_expired_local_executions(limit=limit)
        results = []
        for candidate in candidates:
            try:
                results.append(self.reconcile_once(candidate))
            except (ResearchError, KeyError, TypeError, ValueError) as exc:
                results.append({
                    "execution_id": candidate.get("execution_id"),
                    "observed_version": candidate.get("version"),
                    "probe_outcome": "unavailable",
                    "decision": "deferred",
                    "detail_code": "candidate_reconcile_conflict",
                    "error_code": getattr(exc, "code", "recovery_candidate_invalid"),
                })
        return {
            "operation": "research.local_execution_startup_reconcile",
            "scanned": len(candidates),
            "quarantined": sum(item["decision"] == "quarantined" for item in results),
            "identity_reclaimed": sum(
                item["decision"] == "identity_reclaimed" for item in results
            ),
            "deferred": sum(item["decision"] == "deferred" for item in results),
            "results": results,
            "processes_started": 0,
            "signals_sent": 0,
        }

    def reconcile_once(self, execution: Mapping[str, Any]) -> Mapping[str, Any]:
        refs = CoreRefs(*(str(execution[field]) for field in CoreRefs.__dataclass_fields__))
        execution_id = str(execution["execution_id"])
        version = int(execution["version"])
        release_intent = execution.get("launcher_release_requested_at")
        if execution.get("state") == "spawn_pending" and release_intent is None:
            quarantined = self._authority.quarantine_expired_local_spawn(
                refs=refs, execution_id=execution_id, expected_version=version,
            )
            observation = quarantined.get("recovery_observation")
            if isinstance(observation, Mapping):
                return {
                    "execution_id": execution_id,
                    "observed_version": version,
                    "probe_outcome": "not_released",
                    "decision": "quarantined",
                    "detail_code": "pre_release_lease_expired",
                    "observation_id": observation["observation_id"],
                }
            return self._record(
                refs=refs, execution=execution, probe_outcome="not_released",
                decision="quarantined", detail_code="pre_release_lease_expired",
            )

        identity = execution.get("identity")
        if not isinstance(identity, Mapping):
            launcher = execution.get("launcher_identity")
            outcome, observed = self._probe(launcher)
            spec = execution.get("spec")
            stable_fields = {
                "pid", "pgid", "session_id", "process_start_identity", "boot_id",
            }
            approved_target = (
                outcome == "present"
                and observed is not None
                and isinstance(launcher, Mapping)
                and isinstance(spec, Mapping)
                and all(
                    observed.public_snapshot().get(field) == launcher.get(field)
                    for field in stable_fields
                )
                and observed.argv_hash in {
                    spec.get("argv_hash"), spec.get("runtime_argv_hash"),
                }
                and observed.argv_tail_hash == spec.get("argv_tail_hash")
                and observed.executable_sha256 == spec.get("executable_sha256")
                and observed.executable_path == spec.get("executable_path")
                and observed.executable_device == spec.get("executable_device")
                and observed.executable_inode == spec.get("executable_inode")
            )
            if approved_target:
                confirmed_outcome, confirmed = self._probe(
                    observed.public_snapshot()
                )
                confirmed_snapshot = (
                    confirmed.public_snapshot() if confirmed is not None else None
                )
                if (
                    confirmed_outcome != "present" or confirmed is None
                    or not isinstance(confirmed_snapshot, Mapping)
                    or any(
                        confirmed_snapshot.get(field)
                        != observed.public_snapshot().get(field)
                        for field in set(observed.public_snapshot()) - {"ppid"}
                    )
                ):
                    return self._record(
                        refs=refs, execution=execution,
                        probe_outcome=confirmed_outcome, decision="deferred",
                        detail_code="pre_claim_identity_changed",
                        expected_identity=launcher, observed_identity=confirmed,
                    )
                owner_token = self._owner_token(execution_id)
                lease_expires_at = self._lease_expires_at()
                bound = self._authority.reclaim_and_bind_expired_local_spawn_target(
                    refs=refs, execution_id=execution_id, expected_version=version,
                    owner_token=owner_token,
                    owner_lease_expires_at=lease_expires_at,
                    observed_identity=observed.public_snapshot(),
                )
                observation = bound.get("recovery_observation")
                if not isinstance(observation, Mapping):
                    raise ResearchError(
                        "research.local_execution_recovery_invalid",
                        "atomic spawn recovery omitted its Core observation",
                    )
                return {
                    "execution_id": execution_id,
                    "observed_version": version,
                    "probe_outcome": "present",
                    "decision": "identity_reclaimed",
                    "detail_code": "released_target_bound_supervision_deferred",
                    "observation_id": observation["observation_id"],
                }
            return self._record(
                refs=refs, execution=execution, probe_outcome=outcome,
                decision="deferred", detail_code="released_target_identity_missing",
                expected_identity=launcher, observed_identity=observed,
            )

        outcome, observed = self._probe(identity)
        observed_snapshot = observed.public_snapshot() if observed is not None else None
        stable_fields = set(identity) - {"ppid"}
        if (
            outcome != "present" or observed is None
            or not isinstance(observed_snapshot, Mapping)
            or set(observed_snapshot) != set(identity)
            or any(observed_snapshot.get(field) != identity.get(field) for field in stable_fields)
        ):
            if outcome == "present":
                outcome = "mismatch"
            return self._record(
                refs=refs, execution=execution, probe_outcome=outcome,
                decision="deferred", detail_code="target_identity_not_adoptable",
                expected_identity=identity, observed_identity=observed,
            )

        confirmed_outcome, confirmed = self._probe(observed.public_snapshot())
        confirmed_snapshot = (
            confirmed.public_snapshot() if confirmed is not None else None
        )
        if (
            confirmed_outcome != "present" or confirmed is None
            or not isinstance(confirmed_snapshot, Mapping)
            or any(
                confirmed_snapshot.get(field) != observed_snapshot.get(field)
                for field in set(observed_snapshot) - {"ppid"}
            )
        ):
            return self._record(
                refs=refs, execution=execution,
                probe_outcome=confirmed_outcome,
                decision="deferred", detail_code="pre_claim_identity_changed",
                expected_identity=identity, observed_identity=confirmed,
            )
        owner_token = self._owner_token(execution_id)
        lease_expires_at = self._lease_expires_at()
        reclaimed = self._authority.reclaim_local_execution_owner(
            refs=refs, execution_id=execution_id, expected_version=version,
            owner_token=owner_token, owner_lease_expires_at=lease_expires_at,
            observed_identity=observed.public_snapshot(),
        )
        observation = reclaimed.get("recovery_observation")
        if not isinstance(observation, Mapping):
            raise ResearchError(
                "research.local_execution_recovery_invalid",
                "atomic owner recovery omitted its Core observation",
            )
        return {
            "execution_id": execution_id,
            "observed_version": version,
            "probe_outcome": "present",
            "decision": "identity_reclaimed",
            "detail_code": "exact_target_reclaimed_supervision_deferred",
            "observation_id": observation["observation_id"],
        }

    def _owner_token(self, execution_id: str) -> str:
        return "local_recovery_" + canonical_hash({
            "execution_id": execution_id,
            "pid": os.getpid(),
            "monotonic_ns": time.monotonic_ns(),
        })[:24]

    def _lease_expires_at(self) -> str:
        return (
            datetime.now(timezone.utc) + timedelta(seconds=self._lease_seconds)
        ).isoformat().replace("+00:00", "Z")

    def _record(
        self,
        *,
        refs: CoreRefs,
        execution: Mapping[str, Any],
        probe_outcome: str,
        decision: str,
        detail_code: str,
        expected_identity: Mapping[str, Any] | None = None,
        observed_identity: LocalProcessIdentity | None = None,
    ) -> Mapping[str, Any]:
        expected_hash = canonical_hash(expected_identity) if expected_identity else None
        observed_hash = (
            canonical_hash(observed_identity.public_snapshot())
            if observed_identity is not None else None
        )
        observation = self._authority.record_local_recovery_observation(
            refs=refs, execution_id=str(execution["execution_id"]),
            observed_version=int(execution["version"]),
            probe_outcome=probe_outcome, decision=decision,
            detail_code=detail_code, expected_identity_hash=expected_hash,
            observed_identity_hash=observed_hash,
        )
        return {
            "execution_id": execution["execution_id"],
            "observed_version": execution["version"],
            "probe_outcome": probe_outcome,
            "decision": decision,
            "detail_code": detail_code,
            "observation_id": observation["observation_id"],
        }

    def _probe(
        self, expected: Any,
    ) -> tuple[str, LocalProcessIdentity | None]:
        if not isinstance(expected, Mapping):
            return "unavailable", None
        pid = expected.get("pid")
        if not isinstance(pid, int) or isinstance(pid, bool) or pid <= 1:
            return "unavailable", None
        try:
            return "present", self._identity_probe(pid)
        except ResearchError:
            try:
                os.kill(pid, 0)
            except ProcessLookupError:
                return "absent", None
            except (PermissionError, OSError):
                return "unavailable", None
            return "unavailable", None


__all__ = ["LocalExecutionRecoveryCoordinator"]
