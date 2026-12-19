"""Stable Career Sim error taxonomy."""

from __future__ import annotations

from enum import Enum


class ErrorCode(str, Enum):
    INVALID_ACTION = "career_invalid_action"
    INVALID_ALLOCATION = "career_invalid_energy_allocation"
    STATE_CONFLICT = "career_state_conflict"
    EPISODE_NOT_FOUND = "career_episode_not_found"
    EPISODE_TERMINATED = "career_episode_terminated"
    DUPLICATE_CONFLICT = "career_duplicate_conflict"
    FUTURE_ACCESS_DENIED = "career_future_access_denied"
    PERMISSION_DENIED = "career_permission_denied"
    WORKSPACE_MISMATCH = "career_workspace_mismatch"
    SIMULATOR_UNAVAILABLE = "career_simulator_unavailable"
    SIMULATOR_INCOMPATIBLE = "career_simulator_incompatible"
    SIMULATOR_TIMEOUT = "career_simulator_timeout"
    SIMULATOR_CLEANUP_FAILED = "career_simulator_cleanup_failed"
    HASH_MISMATCH = "career_hash_mismatch"
    REPLAY_DIVERGED = "career_replay_diverged"
    MIGRATION_FAILED = "career_migration_failed"
    BACKUP_INVALID = "career_backup_invalid"
    COST_BUDGET_EXCEEDED = "career_cost_budget_exceeded"


class CareerError(RuntimeError):
    """Machine-readable domain failure."""

    def __init__(self, code: ErrorCode, message: str):
        super().__init__(message)
        self.code = code

    def as_dict(self) -> dict[str, str]:
        return {"code": self.code.value, "message": str(self)}


class IntegrationUnavailable(CareerError):
    def __init__(self, message: str):
        super().__init__(ErrorCode.SIMULATOR_UNAVAILABLE, message)
