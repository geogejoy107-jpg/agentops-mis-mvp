"""Authenticated MIS Core reference resolution for Research HTTP/CLI mounts."""

from __future__ import annotations

import sqlite3
from collections.abc import Mapping
from typing import Any

from templates.research_lab.contracts import CoreRefs

from .research_core import ResearchCoreAdapter


def resolve_authenticated_research_refs(
    conn: sqlite3.Connection,
    core: ResearchCoreAdapter,
    *,
    auth_context: Mapping[str, Any],
    route_references: Mapping[str, Any],
    cancel_control: bool = False,
    runtime_resume_recovery_id: str | None = None,
    runtime_dispatch_recovery_id: str | None = None,
) -> CoreRefs:
    """Build CoreRefs without accepting workspace or actor from request data."""

    mode = str(auth_context.get("mode") or "")
    if mode == "human_session":
        actor_id = str(auth_context.get("account_id") or "")
    elif mode in {"agent_token", "agent_session"}:
        actor_id = str(auth_context.get("agent_id") or "")
    else:
        raise PermissionError("Research template requires bound human or Agent authentication")
    workspace_id = str(auth_context.get("workspace_id") or "")
    if not workspace_id or not actor_id:
        raise PermissionError("Research authentication lacks bound workspace or actor")
    forbidden = {"workspace_id", "actor_id"}.intersection(route_references)
    if forbidden:
        raise ValueError("Research route references cannot override authenticated authority")
    refs = CoreRefs(
        workspace_id=workspace_id,
        project_id=str(route_references.get("project_id") or ""),
        task_id=str(route_references.get("task_id") or ""),
        plan_id=str(route_references.get("plan_id") or ""),
        run_id=str(route_references.get("run_id") or ""),
        actor_id=actor_id,
    )
    if runtime_resume_recovery_id is not None:
        core.assert_runtime_resume_recovery_references(
            runtime_request_id=runtime_resume_recovery_id, refs=refs,
        )
        return refs
    if runtime_dispatch_recovery_id is not None:
        core.assert_runtime_dispatch_recovery_references(
            runtime_request_id=runtime_dispatch_recovery_id, refs=refs,
        )
        return refs
    validator = (
        core.assert_cancel_control_references
        if cancel_control
        else core.assert_core_references
    )
    validator(
        workspace_id=refs.workspace_id,
        references={
            "project_id": refs.project_id,
            "task_id": refs.task_id,
            "plan_id": refs.plan_id,
            "run_id": refs.run_id,
            "actor_id": refs.actor_id,
        },
    )
    return refs


__all__ = ["resolve_authenticated_research_refs"]
