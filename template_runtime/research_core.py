"""MIS Core persistence and execute-once ports for the Research template."""

from __future__ import annotations

import hashlib
import html
import json
import math
import os
import re
import secrets
import sqlite3
import stat
import unicodedata
from datetime import datetime, timedelta, timezone
from collections.abc import Callable, Mapping, Sequence
from contextlib import contextmanager, nullcontext
from typing import Any, Protocol, runtime_checkable

from templates.research_lab.contracts import (
    CoreRefs,
    JobAttemptState,
    ResearchError,
    TrialState,
    canonical_hash,
    transition_attempt,
    transition_trial,
)
from templates.research_lab.trust import (
    CoreReceiptVerifier,
    receipt_purpose,
    reject_sensitive_text,
    require_core_receipt,
)
from agentops_mis_core.approval_wall import (
    prepared_action_hash_verification,
    prepared_action_stored_args,
)

from .core_receipt_issuer import CORE_RECEIPT_AUDIT_SCHEMA_SQL, CoreReceiptIssuer
from .protocols import RuntimeRequest
from .trust import _verify_canonical_audit_anchor


_RESEARCH_CORE_AUTHORITIES = frozenset(
    {
        "run",
        "prepared_action",
        "approval",
        "artifact",
        "evaluation",
        "evidence",
        "identity",
        "permission",
        "audit",
        "plan",
        "task",
    }
)

_RESEARCH_PERMISSION_SCOPES = {
    "research_lab.permission.read": "template",
    "research_lab.permission.experiment.write": "project",
    "research_lab.permission.compute.local": "run",
    "research_lab.permission.compute.cancel": "run",
    "research_lab.permission.compute.remote": "run",
    "research_lab.permission.migration.apply": "run",
    "research_lab.permission.migration.restore": "run",
    "research_lab.permission.claim.review": "project",
}

_LEGACY_RESEARCH_TABLES = frozenset({
    "research_experiments", "research_trials", "research_attempts",
    "research_metrics", "artifacts",
})
_LEGACY_RESEARCH_REQUIRED_COLUMNS = {
    "research_experiments": frozenset({"experiment_id", "workspace_id"}),
    "research_trials": frozenset({"trial_id", "workspace_id"}),
    "research_attempts": frozenset({"attempt_id", "workspace_id", "run_id"}),
    "research_metrics": frozenset({"metric_id", "workspace_id"}),
    "artifacts": frozenset({"artifact_id", "run_id", "artifact_type"}),
}
_LEGACY_RESEARCH_RECORD_LIMIT = 10_000
_RESEARCH_ARTIFACT_TEXT_MEDIA_TYPES = frozenset({
    "application/json",
    "application/x-tex",
    "text/markdown",
    "text/x-tex",
})
_BDCI_ENTRY_MEDIA_TYPES = {
    "evaluation/evaluate.py": "text/x-python",
    "paper/iclr-export.tex": "application/x-tex",
    "paper/short-paper.md": "text/markdown",
    "submission/claims.json": "application/json",
    "submission/input-output-manifest.json": "application/json",
    "submission/reproducibility.json": "application/json",
}
_BDCI_REQUIRED_OUTPUTS = [
    "short_paper",
    "iclr_export",
    "reproducibility_bundle",
    "evaluation_script",
    "input_output_manifest",
    "submission_package",
]
_RESEARCH_ARTIFACT_CONTENT_LIMIT = 1024 * 1024
_RESEARCH_BDCI_PACKAGE_LIMIT = 4 * 1024 * 1024
_RESEARCH_LITERATURE_RESULT_LIMIT = 20
_RESEARCH_LITERATURE_METADATA_MEDIA_TYPE = (
    "application/vnd.agentops.crossref-metadata+json"
)
_RESEARCH_SAFE_ID = re.compile(r"[A-Za-z0-9][A-Za-z0-9_.:-]{0,127}")
_RESEARCH_CANONICAL_DOI = re.compile(r"10\.\d{4,9}/[-._;()/:a-z0-9]+")
_RESEARCH_ATTEMPT_EXECUTION_STAGE_FIELDS = frozenset({
    "attempt_id", "dispatch_id", "execution_id", "executor",
    "compute_target_id", "dispatch_state", "prepared_action_id",
    "approval_id", "authorization_receipt_hash",
    "execution_dispatch_receipt_hash", "execution_dispatch_receipt",
    "execution_gateway_audit_id", "execution_gateway_authority",
    "dispatch_durably_observed", "external_side_effects_performed",
    "dispatched_at",
})


RESEARCH_CORE_SCHEMA_SQL = """
CREATE TABLE IF NOT EXISTS template_core_projects_v1 (
    workspace_id TEXT NOT NULL,
    project_id TEXT NOT NULL,
    status TEXT NOT NULL CHECK(status IN ('active','archived')),
    created_at TEXT NOT NULL,
    PRIMARY KEY(workspace_id,project_id)
);

CREATE TABLE IF NOT EXISTS template_core_research_runtime_attestations_v1 (
    runtime_receipt_id TEXT PRIMARY KEY,
    runtime_request_id TEXT NOT NULL,
    workspace_id TEXT NOT NULL,
    project_id TEXT NOT NULL,
    template_id TEXT NOT NULL CHECK(template_id='research_lab'),
    profile_id TEXT,
    run_id TEXT NOT NULL,
    agent_id TEXT NOT NULL,
    team_id TEXT,
    role TEXT NOT NULL,
    request_hash TEXT NOT NULL CHECK(length(request_hash)=64),
    runtime_receipt_hash TEXT NOT NULL CHECK(length(runtime_receipt_hash)=64),
    runtime_receipt_document_hash TEXT NOT NULL CHECK(length(runtime_receipt_document_hash)=64),
    policy_hash TEXT NOT NULL CHECK(length(policy_hash)=64),
    input_ref TEXT NOT NULL,
    provider TEXT NOT NULL,
    model TEXT NOT NULL,
    output_schema_version TEXT NOT NULL,
    expected_output_schema_hash TEXT NOT NULL CHECK(length(expected_output_schema_hash)=64),
    attestation_receipt_hash TEXT NOT NULL CHECK(length(attestation_receipt_hash)=64),
    receipt_json TEXT NOT NULL,
    attested_at TEXT NOT NULL,
    UNIQUE(runtime_request_id,runtime_receipt_hash),
    FOREIGN KEY(runtime_receipt_id)
      REFERENCES template_runtime_receipts_v1(runtime_receipt_id),
    FOREIGN KEY(runtime_request_id)
      REFERENCES template_runtime_requests_v1(runtime_request_id)
);

CREATE TRIGGER IF NOT EXISTS trg_template_core_research_runtime_attestations_no_update
BEFORE UPDATE ON template_core_research_runtime_attestations_v1
BEGIN
    SELECT RAISE(ABORT, 'Research runtime attestations are immutable');
END;

CREATE TRIGGER IF NOT EXISTS trg_template_core_research_runtime_attestations_no_delete
BEFORE DELETE ON template_core_research_runtime_attestations_v1
BEGIN
    SELECT RAISE(ABORT, 'Research runtime attestations are append-only');
END;

CREATE TABLE IF NOT EXISTS template_core_research_runtime_output_attestations_v1 (
    runtime_receipt_id TEXT PRIMARY KEY,
    runtime_request_id TEXT NOT NULL,
    request_hash TEXT NOT NULL CHECK(length(request_hash)=64),
    runtime_receipt_hash TEXT NOT NULL CHECK(length(runtime_receipt_hash)=64),
    runtime_receipt_document_hash TEXT NOT NULL CHECK(length(runtime_receipt_document_hash)=64),
    workspace_id TEXT NOT NULL,
    project_id TEXT NOT NULL,
    task_id TEXT NOT NULL,
    plan_id TEXT NOT NULL,
    run_id TEXT NOT NULL,
    agent_id TEXT NOT NULL,
    role TEXT NOT NULL,
    output_ref TEXT NOT NULL,
    artifact_id TEXT NOT NULL,
    media_type TEXT NOT NULL CHECK(media_type='application/json'),
    content_sha256 TEXT NOT NULL CHECK(length(content_sha256)=64),
    size_bytes INTEGER NOT NULL CHECK(size_bytes>=1 AND size_bytes<=1048576),
    artifact_created_at TEXT NOT NULL,
    content_ingested_at TEXT NOT NULL,
    output_schema_version TEXT NOT NULL,
    output_schema_hash TEXT NOT NULL CHECK(length(output_schema_hash)=64),
    structured_output_hash TEXT NOT NULL CHECK(length(structured_output_hash)=64),
    attestation_receipt_hash TEXT NOT NULL UNIQUE CHECK(length(attestation_receipt_hash)=64),
    receipt_json TEXT NOT NULL,
    attested_at TEXT NOT NULL,
    UNIQUE(runtime_request_id,runtime_receipt_hash),
    UNIQUE(workspace_id,project_id,artifact_id),
    FOREIGN KEY(runtime_receipt_id)
      REFERENCES template_core_research_runtime_attestations_v1(runtime_receipt_id),
    FOREIGN KEY(workspace_id,project_id,artifact_id)
      REFERENCES template_core_research_artifact_content_v1(
        workspace_id,project_id,artifact_id
      )
);

CREATE TRIGGER IF NOT EXISTS trg_template_core_research_runtime_output_attestations_no_update
BEFORE UPDATE ON template_core_research_runtime_output_attestations_v1
BEGIN
    SELECT RAISE(ABORT, 'Research runtime output attestations are immutable');
END;

CREATE TRIGGER IF NOT EXISTS trg_template_core_research_runtime_output_attestations_no_delete
BEFORE DELETE ON template_core_research_runtime_output_attestations_v1
BEGIN
    SELECT RAISE(ABORT, 'Research runtime output attestations are append-only');
END;

CREATE TABLE IF NOT EXISTS template_core_research_runtime_resume_attestations_v1 (
    runtime_receipt_id TEXT PRIMARY KEY,
    runtime_request_id TEXT NOT NULL,
    checkpoint_ref TEXT NOT NULL,
    action_hash TEXT NOT NULL CHECK(length(action_hash)=64),
    runtime_receipt_hash TEXT NOT NULL CHECK(length(runtime_receipt_hash)=64),
    runtime_receipt_document_hash TEXT NOT NULL CHECK(length(runtime_receipt_document_hash)=64),
    approval_id TEXT NOT NULL,
    prepared_action_id TEXT NOT NULL,
    state TEXT NOT NULL,
    output_ref TEXT,
    output_committed INTEGER NOT NULL CHECK(output_committed IN (0,1)),
    outbox_receipt_hash TEXT,
    output_attestation_receipt_hash TEXT,
    runtime_output_commit_receipt_hash TEXT,
    attestation_receipt_hash TEXT NOT NULL UNIQUE CHECK(length(attestation_receipt_hash)=64),
    receipt_json TEXT NOT NULL,
    attested_at TEXT NOT NULL,
    FOREIGN KEY(runtime_receipt_id)
      REFERENCES template_runtime_receipts_v1(runtime_receipt_id),
    FOREIGN KEY(runtime_request_id)
      REFERENCES template_runtime_requests_v1(runtime_request_id)
);

CREATE TRIGGER IF NOT EXISTS trg_template_core_research_runtime_resume_attestations_no_update
BEFORE UPDATE ON template_core_research_runtime_resume_attestations_v1
BEGIN
    SELECT RAISE(ABORT, 'Research runtime resume attestations are immutable');
END;

CREATE TRIGGER IF NOT EXISTS trg_template_core_research_runtime_resume_attestations_no_delete
BEFORE DELETE ON template_core_research_runtime_resume_attestations_v1
BEGIN
    SELECT RAISE(ABORT, 'Research runtime resume attestations are append-only');
END;

CREATE TABLE IF NOT EXISTS template_core_research_runtime_resume_authorizations_v1 (
    runtime_request_id TEXT PRIMARY KEY,
    request_hash TEXT NOT NULL CHECK(length(request_hash)=64),
    checkpoint_ref TEXT NOT NULL,
    action_hash TEXT NOT NULL CHECK(length(action_hash)=64),
    resume_intent_token TEXT NOT NULL UNIQUE CHECK(length(resume_intent_token)=64),
    approval_id TEXT NOT NULL,
    prepared_action_id TEXT NOT NULL,
    workspace_id TEXT NOT NULL,
    project_id TEXT NOT NULL,
    task_id TEXT NOT NULL,
    plan_id TEXT NOT NULL,
    run_id TEXT NOT NULL,
    agent_id TEXT NOT NULL,
    approval_expires_at TEXT,
    prepared_action_expires_at TEXT,
    consumed_at TEXT NOT NULL,
    authorization_receipt_hash TEXT NOT NULL UNIQUE CHECK(length(authorization_receipt_hash)=64),
    receipt_json TEXT NOT NULL,
    FOREIGN KEY(runtime_request_id)
      REFERENCES template_runtime_requests_v1(runtime_request_id)
);

CREATE TRIGGER IF NOT EXISTS trg_template_core_research_runtime_resume_authorizations_no_update
BEFORE UPDATE ON template_core_research_runtime_resume_authorizations_v1
BEGIN
    SELECT RAISE(ABORT, 'Research runtime resume authorizations are immutable');
END;

CREATE TRIGGER IF NOT EXISTS trg_template_core_research_runtime_resume_authorizations_no_delete
BEFORE DELETE ON template_core_research_runtime_resume_authorizations_v1
BEGIN
    SELECT RAISE(ABORT, 'Research runtime resume authorizations are append-only');
END;

CREATE TABLE IF NOT EXISTS template_core_research_runtime_dispatch_authorizations_v1 (
    runtime_request_id TEXT PRIMARY KEY,
    request_hash TEXT NOT NULL CHECK(length(request_hash)=64),
    start_intent_token TEXT NOT NULL UNIQUE CHECK(length(start_intent_token)=64),
    operation_request_hash TEXT NOT NULL CHECK(length(operation_request_hash)=64),
    operation_idempotency_key TEXT NOT NULL,
    workspace_id TEXT NOT NULL,
    project_id TEXT NOT NULL,
    task_id TEXT NOT NULL,
    plan_id TEXT NOT NULL,
    run_id TEXT NOT NULL,
    actor_id TEXT NOT NULL,
    agent_id TEXT NOT NULL,
    input_event_id TEXT NOT NULL UNIQUE,
    input_event_hash TEXT NOT NULL CHECK(length(input_event_hash)=64),
    input_event_type TEXT NOT NULL,
    input_ref TEXT NOT NULL,
    input_artifact_id TEXT NOT NULL,
    input_artifact_sha256 TEXT NOT NULL CHECK(length(input_artifact_sha256)=64),
    role TEXT NOT NULL,
    profile_id TEXT,
    team_id TEXT NOT NULL,
    provider TEXT NOT NULL CHECK(provider='openjiuwen'),
    model TEXT NOT NULL,
    policy_hash TEXT NOT NULL CHECK(length(policy_hash)=64),
    output_schema_version TEXT NOT NULL,
    output_schema_hash TEXT NOT NULL CHECK(length(output_schema_hash)=64),
    approval_id TEXT NOT NULL,
    prepared_action_id TEXT NOT NULL,
    action_hash TEXT NOT NULL CHECK(length(action_hash)=64),
    permission_receipt_hash TEXT NOT NULL CHECK(length(permission_receipt_hash)=64),
    approval_expires_at TEXT,
    prepared_action_expires_at TEXT,
    consumed_at TEXT NOT NULL,
    authorization_receipt_hash TEXT NOT NULL UNIQUE CHECK(length(authorization_receipt_hash)=64),
    receipt_json TEXT NOT NULL,
    FOREIGN KEY(runtime_request_id)
      REFERENCES template_runtime_requests_v1(runtime_request_id)
);

CREATE TRIGGER IF NOT EXISTS trg_template_core_research_runtime_dispatch_authorizations_no_update
BEFORE UPDATE ON template_core_research_runtime_dispatch_authorizations_v1
BEGIN
    SELECT RAISE(ABORT, 'Research runtime dispatch authorizations are immutable');
END;

CREATE TRIGGER IF NOT EXISTS trg_template_core_research_runtime_dispatch_authorizations_no_delete
BEFORE DELETE ON template_core_research_runtime_dispatch_authorizations_v1
BEGIN
    SELECT RAISE(ABORT, 'Research runtime dispatch authorizations are append-only');
END;

CREATE TABLE IF NOT EXISTS template_core_research_authority_v1 (
    workspace_id TEXT NOT NULL,
    project_id TEXT NOT NULL,
    authority_kind TEXT NOT NULL,
    record_id TEXT NOT NULL,
    payload_json TEXT NOT NULL,
    payload_hash TEXT NOT NULL,
    status TEXT NOT NULL CHECK(status IN ('active','revoked')),
    created_at TEXT NOT NULL,
    PRIMARY KEY(workspace_id,project_id,authority_kind,record_id),
    FOREIGN KEY(workspace_id,project_id)
      REFERENCES template_core_projects_v1(workspace_id,project_id)
);

CREATE TABLE IF NOT EXISTS template_core_research_compute_targets_v1 (
    workspace_id TEXT NOT NULL,
    project_id TEXT NOT NULL,
    compute_target_id TEXT NOT NULL,
    executor TEXT NOT NULL CHECK(executor IN ('local','ssh','slurm')),
    status TEXT NOT NULL CHECK(status IN ('active','disabled')),
    budget_allowed INTEGER NOT NULL CHECK(budget_allowed IN (0,1)),
    concurrency_allowed INTEGER NOT NULL CHECK(concurrency_allowed IN (0,1)),
    retry_allowed INTEGER NOT NULL CHECK(retry_allowed IN (0,1)),
    approval_satisfied INTEGER NOT NULL CHECK(approval_satisfied IN (0,1)),
    max_attempt_number INTEGER NOT NULL CHECK(max_attempt_number >= 1),
    configured_at TEXT NOT NULL,
    PRIMARY KEY(workspace_id,project_id,compute_target_id),
    FOREIGN KEY(workspace_id,project_id)
      REFERENCES template_core_projects_v1(workspace_id,project_id)
);

CREATE TABLE IF NOT EXISTS template_core_research_admissions_v1 (
    request_hash TEXT PRIMARY KEY,
    workspace_id TEXT NOT NULL,
    project_id TEXT NOT NULL,
    run_id TEXT NOT NULL,
    decision TEXT NOT NULL CHECK(decision IN ('allow','deny')),
    receipt_json TEXT NOT NULL,
    evaluated_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS template_core_research_attempt_dispatch_authorizations_v1 (
    operation_request_hash TEXT PRIMARY KEY CHECK(length(operation_request_hash)=64),
    workspace_id TEXT NOT NULL,
    project_id TEXT NOT NULL,
    task_id TEXT NOT NULL,
    plan_id TEXT NOT NULL,
    run_id TEXT NOT NULL,
    actor_id TEXT NOT NULL,
    attempt_id TEXT NOT NULL,
    trial_id TEXT NOT NULL,
    executor TEXT NOT NULL CHECK(executor IN ('local','ssh','slurm')),
    compute_target_id TEXT NOT NULL,
    attempt_version INTEGER NOT NULL CHECK(attempt_version >= 1),
    attempt_value_hash TEXT NOT NULL CHECK(length(attempt_value_hash)=64),
    attempt_history_hash TEXT NOT NULL CHECK(length(attempt_history_hash)=64),
    trial_version INTEGER NOT NULL CHECK(trial_version >= 1),
    trial_value_hash TEXT NOT NULL CHECK(length(trial_value_hash)=64),
    trial_history_hash TEXT NOT NULL CHECK(length(trial_history_hash)=64),
    admission_receipt_hash TEXT NOT NULL CHECK(length(admission_receipt_hash)=64),
    authorization_receipt_hash TEXT NOT NULL CHECK(length(authorization_receipt_hash)=64),
    execution_lease_id TEXT NOT NULL,
    launch_spec_json TEXT NOT NULL,
    launch_spec_hash TEXT NOT NULL CHECK(length(launch_spec_hash)=64),
    gateway_audience TEXT NOT NULL,
    gateway_origin_hash TEXT NOT NULL CHECK(length(gateway_origin_hash)=64),
    gateway_signer_key_id TEXT NOT NULL,
    gateway_signer_fingerprint TEXT NOT NULL CHECK(length(gateway_signer_fingerprint)=64),
    receipt_json TEXT NOT NULL,
    authorized_at TEXT NOT NULL,
    FOREIGN KEY(workspace_id,operation_request_hash)
      REFERENCES template_core_research_execution_authorizations_v1(workspace_id,request_hash)
);

CREATE TRIGGER IF NOT EXISTS trg_template_core_research_attempt_dispatch_auth_no_update
BEFORE UPDATE ON template_core_research_attempt_dispatch_authorizations_v1
BEGIN
    SELECT RAISE(ABORT, 'Research Attempt dispatch authorizations are immutable');
END;

CREATE TRIGGER IF NOT EXISTS trg_template_core_research_attempt_dispatch_auth_no_delete
BEFORE DELETE ON template_core_research_attempt_dispatch_authorizations_v1
BEGIN
    SELECT RAISE(ABORT, 'Research Attempt dispatch authorizations are append-only');
END;

CREATE TABLE IF NOT EXISTS template_core_research_attempt_execution_commits_v1 (
    operation_request_hash TEXT PRIMARY KEY CHECK(length(operation_request_hash)=64),
    workspace_id TEXT NOT NULL,
    project_id TEXT NOT NULL,
    task_id TEXT NOT NULL,
    plan_id TEXT NOT NULL,
    run_id TEXT NOT NULL,
    actor_id TEXT NOT NULL,
    idempotency_key TEXT NOT NULL,
    requested_at TEXT NOT NULL,
    attempt_id TEXT NOT NULL,
    prepared_action_id TEXT NOT NULL,
    approval_id TEXT NOT NULL,
    dispatch_id TEXT NOT NULL,
    execution_id TEXT NOT NULL,
    executor TEXT NOT NULL CHECK(executor IN ('local','ssh','slurm')),
    compute_target_id TEXT NOT NULL,
    trial_id TEXT NOT NULL,
    attempt_state TEXT NOT NULL CHECK(attempt_state='running'),
    attempt_version INTEGER NOT NULL CHECK(attempt_version >= 1),
    attempt_value_hash TEXT NOT NULL CHECK(length(attempt_value_hash)=64),
    attempt_history_hash TEXT NOT NULL CHECK(length(attempt_history_hash)=64),
    trial_version INTEGER NOT NULL CHECK(trial_version >= 1),
    trial_value_hash TEXT NOT NULL CHECK(length(trial_value_hash)=64),
    trial_history_hash TEXT NOT NULL CHECK(length(trial_history_hash)=64),
    submitted_event_id TEXT NOT NULL UNIQUE,
    submitted_event_hash TEXT NOT NULL CHECK(length(submitted_event_hash)=64),
    running_event_id TEXT NOT NULL UNIQUE,
    running_event_hash TEXT NOT NULL CHECK(length(running_event_hash)=64),
    trial_event_id TEXT NOT NULL UNIQUE,
    trial_event_hash TEXT NOT NULL CHECK(length(trial_event_hash)=64),
    dispatch_receipt_hash TEXT NOT NULL CHECK(length(dispatch_receipt_hash)=64),
    authorization_receipt_hash TEXT NOT NULL CHECK(length(authorization_receipt_hash)=64),
    execution_receipt_hash TEXT NOT NULL CHECK(length(execution_receipt_hash)=64),
    audit_id TEXT NOT NULL UNIQUE,
    receipt_json TEXT NOT NULL,
    committed_at TEXT NOT NULL,
    UNIQUE(workspace_id,idempotency_key),
    FOREIGN KEY(workspace_id,operation_request_hash)
      REFERENCES template_core_research_execution_authorizations_v1(workspace_id,request_hash)
);

CREATE TRIGGER IF NOT EXISTS trg_template_core_research_attempt_execution_commits_no_update
BEFORE UPDATE ON template_core_research_attempt_execution_commits_v1
BEGIN
    SELECT RAISE(ABORT, 'Research Attempt execution commits are immutable');
END;

CREATE TRIGGER IF NOT EXISTS trg_template_core_research_attempt_execution_commits_no_delete
BEFORE DELETE ON template_core_research_attempt_execution_commits_v1
BEGIN
    SELECT RAISE(ABORT, 'Research Attempt execution commits are append-only');
END;

CREATE TABLE IF NOT EXISTS template_core_research_execution_authorizations_v1 (
    request_hash TEXT NOT NULL CHECK(length(request_hash)=64),
    workspace_id TEXT NOT NULL,
    project_id TEXT NOT NULL,
    task_id TEXT NOT NULL,
    plan_id TEXT NOT NULL,
    run_id TEXT NOT NULL,
    actor_id TEXT NOT NULL,
    tool_id TEXT NOT NULL,
    prepared_action_id TEXT NOT NULL UNIQUE,
    approval_id TEXT NOT NULL UNIQUE,
    action_hash TEXT NOT NULL CHECK(length(action_hash)=64),
    execution_lease_id TEXT NOT NULL UNIQUE,
    receipt_json TEXT NOT NULL,
    authorized_at TEXT NOT NULL,
    PRIMARY KEY(workspace_id,request_hash)
);

CREATE TRIGGER IF NOT EXISTS trg_template_core_research_execution_auth_no_update
BEFORE UPDATE ON template_core_research_execution_authorizations_v1
BEGIN
    SELECT RAISE(ABORT, 'Research execution authorizations are append-only');
END;

CREATE TRIGGER IF NOT EXISTS trg_template_core_research_execution_auth_no_delete
BEFORE DELETE ON template_core_research_execution_authorizations_v1
BEGIN
    SELECT RAISE(ABORT, 'Research execution authorizations are append-only');
END;

CREATE TABLE IF NOT EXISTS template_core_research_local_executions_v1 (
    execution_id TEXT PRIMARY KEY,
    workspace_id TEXT NOT NULL,
    project_id TEXT NOT NULL,
    task_id TEXT NOT NULL,
    plan_id TEXT NOT NULL,
    run_id TEXT NOT NULL,
    actor_id TEXT NOT NULL,
    attempt_id TEXT NOT NULL,
    request_hash TEXT NOT NULL CHECK(length(request_hash)=64),
    execution_lease_id TEXT NOT NULL UNIQUE,
    prepared_action_id TEXT NOT NULL UNIQUE,
    approval_id TEXT NOT NULL UNIQUE,
    spec_json TEXT NOT NULL,
    spec_hash TEXT NOT NULL CHECK(length(spec_hash)=64),
    state TEXT NOT NULL CHECK(state IN (
      'reserved','spawn_pending','running','cancel_requested','terminating',
      'completed','failed','cancelled','timed_out','unknown'
    )),
    version INTEGER NOT NULL CHECK(version >= 1),
    owner_token TEXT,
    owner_lease_expires_at TEXT,
    output_identity_json TEXT,
    output_identity_hash TEXT,
    launcher_identity_json TEXT,
    launcher_identity_hash TEXT,
    launcher_release_requested_at TEXT,
    identity_json TEXT,
    identity_hash TEXT,
    terminal_receipt_json TEXT,
    terminal_receipt_hash TEXT,
    cancel_request_hash TEXT,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL,
    heartbeat_at TEXT,
    terminal_at TEXT,
    UNIQUE(workspace_id,project_id,attempt_id),
    UNIQUE(workspace_id,request_hash),
    FOREIGN KEY(workspace_id,request_hash) REFERENCES
      template_core_research_execution_authorizations_v1(workspace_id,request_hash),
    CHECK((identity_json IS NULL) = (identity_hash IS NULL)),
    CHECK((output_identity_json IS NULL) = (output_identity_hash IS NULL)),
    CHECK((launcher_identity_json IS NULL) = (launcher_identity_hash IS NULL)),
    CHECK(launcher_release_requested_at IS NULL OR launcher_identity_json IS NOT NULL),
    CHECK(identity_json IS NULL OR launcher_release_requested_at IS NOT NULL),
    CHECK((terminal_receipt_json IS NULL) = (terminal_receipt_hash IS NULL))
);

CREATE TRIGGER IF NOT EXISTS trg_template_core_research_local_execution_immutable
BEFORE UPDATE ON template_core_research_local_executions_v1
WHEN NEW.execution_id != OLD.execution_id
  OR NEW.workspace_id != OLD.workspace_id
  OR NEW.project_id != OLD.project_id
  OR NEW.task_id != OLD.task_id
  OR NEW.plan_id != OLD.plan_id
  OR NEW.run_id != OLD.run_id
  OR NEW.actor_id != OLD.actor_id
  OR NEW.attempt_id != OLD.attempt_id
  OR NEW.request_hash != OLD.request_hash
  OR NEW.execution_lease_id != OLD.execution_lease_id
  OR NEW.prepared_action_id != OLD.prepared_action_id
  OR NEW.approval_id != OLD.approval_id
  OR NEW.spec_json != OLD.spec_json
  OR NEW.spec_hash != OLD.spec_hash
  OR NEW.created_at != OLD.created_at
BEGIN
    SELECT RAISE(ABORT, 'Research local execution authority is immutable');
END;

CREATE TRIGGER IF NOT EXISTS trg_template_core_research_local_transition_guard
BEFORE UPDATE ON template_core_research_local_executions_v1
WHEN NEW.version != OLD.version + 1
  OR NOT (
    (OLD.state='reserved' AND NEW.state='spawn_pending')
    OR (OLD.state='spawn_pending' AND NEW.state IN ('spawn_pending','running','failed'))
    OR (OLD.state='running' AND NEW.state IN (
      'running','cancel_requested','completed','failed','timed_out'
    ))
    OR (OLD.state='cancel_requested' AND NEW.state IN (
      'cancel_requested','terminating','completed','failed','cancelled','timed_out'
    ))
    OR (OLD.state='terminating' AND NEW.state IN (
      'terminating','completed','failed','cancelled','timed_out'
    ))
    OR (OLD.state='unknown' AND NEW.state IN (
      'unknown','running','cancel_requested','completed','failed','cancelled','timed_out'
    ))
  )
  OR (OLD.launcher_identity_json IS NOT NULL AND (
    NEW.launcher_identity_json IS NOT OLD.launcher_identity_json
    OR NEW.launcher_identity_hash IS NOT OLD.launcher_identity_hash
  ))
  OR (OLD.output_identity_json IS NOT NULL AND (
    NEW.output_identity_json IS NOT OLD.output_identity_json
    OR NEW.output_identity_hash IS NOT OLD.output_identity_hash
  ))
  OR (OLD.launcher_release_requested_at IS NOT NULL
      AND NEW.launcher_release_requested_at IS NOT OLD.launcher_release_requested_at)
  OR (OLD.identity_json IS NOT NULL AND (
    NEW.identity_json IS NOT OLD.identity_json
    OR NEW.identity_hash IS NOT OLD.identity_hash
  ))
  OR (OLD.cancel_request_hash IS NOT NULL
      AND NEW.cancel_request_hash IS NOT OLD.cancel_request_hash)
  OR (OLD.terminal_receipt_json IS NOT NULL AND (
    NEW.terminal_receipt_json IS NOT OLD.terminal_receipt_json
    OR NEW.terminal_receipt_hash IS NOT OLD.terminal_receipt_hash
  ))
  OR (OLD.terminal_at IS NOT NULL AND NEW.terminal_at IS NOT OLD.terminal_at)
  OR (OLD.launcher_identity_json IS NULL
      AND NEW.launcher_identity_json IS NOT NULL
      AND NOT (
        OLD.state='spawn_pending' AND NEW.state='spawn_pending'
        AND OLD.output_identity_json IS NOT NULL
        AND OLD.launcher_release_requested_at IS NULL
        AND OLD.identity_json IS NULL
      ))
  OR (OLD.output_identity_json IS NULL AND NEW.output_identity_json IS NOT NULL
      AND NOT (
        OLD.state='spawn_pending' AND NEW.state='spawn_pending'
        AND OLD.launcher_identity_json IS NULL AND OLD.identity_json IS NULL
      ))
  OR (OLD.launcher_release_requested_at IS NULL
      AND NEW.launcher_release_requested_at IS NOT NULL
      AND NOT (
        OLD.state='spawn_pending' AND NEW.state='spawn_pending'
        AND OLD.output_identity_json IS NOT NULL
        AND OLD.launcher_identity_json IS NOT NULL
        AND OLD.identity_json IS NULL
      ))
  OR (OLD.identity_json IS NULL AND NEW.identity_json IS NOT NULL
      AND NOT (
        OLD.state='spawn_pending' AND NEW.state='running'
        AND OLD.output_identity_json IS NOT NULL
        AND OLD.launcher_identity_json IS NOT NULL
        AND OLD.launcher_release_requested_at IS NOT NULL
      ))
  OR (OLD.cancel_request_hash IS NULL AND NEW.cancel_request_hash IS NOT NULL
      AND NOT (
        OLD.state IN ('running','unknown') AND NEW.state='cancel_requested'
      ))
  OR (OLD.terminal_receipt_json IS NULL
      AND NEW.terminal_receipt_json IS NOT NULL
      AND NEW.state NOT IN ('completed','failed','cancelled','timed_out'))
  OR (NEW.launcher_identity_json IS NOT NULL
      AND NEW.output_identity_json IS NULL)
  OR (NEW.launcher_release_requested_at IS NOT NULL AND (
      NEW.output_identity_json IS NULL OR NEW.launcher_identity_json IS NULL
  ))
  OR (NEW.identity_json IS NOT NULL AND (
      NEW.output_identity_json IS NULL OR NEW.launcher_identity_json IS NULL
      OR NEW.launcher_release_requested_at IS NULL
  ))
  OR (NEW.state IN ('running','cancel_requested','terminating','unknown')
      AND NEW.identity_json IS NULL)
  OR (OLD.state='spawn_pending'
      AND NEW.state IN ('completed','failed','cancelled','timed_out')
      AND (
        NEW.launcher_release_requested_at IS NOT NULL
        OR NEW.identity_json IS NOT NULL
      ))
  OR (NEW.state IN ('completed','failed','cancelled','timed_out') AND (
    NEW.terminal_receipt_json IS NULL OR NEW.terminal_receipt_hash IS NULL
    OR NEW.terminal_at IS NULL OR NEW.owner_token IS NOT NULL
    OR NEW.owner_lease_expires_at IS NOT NULL
  ))
BEGIN
    SELECT RAISE(ABORT, 'Research local execution transition is invalid');
END;

CREATE TRIGGER IF NOT EXISTS trg_template_core_research_local_terminal_immutable
BEFORE UPDATE ON template_core_research_local_executions_v1
WHEN OLD.state IN ('completed','failed','cancelled','timed_out')
BEGIN
    SELECT RAISE(ABORT, 'Research local execution terminal evidence is immutable');
END;

CREATE TRIGGER IF NOT EXISTS trg_template_core_research_local_no_delete
BEFORE DELETE ON template_core_research_local_executions_v1
BEGIN
    SELECT RAISE(ABORT, 'Research local execution ledger is append-only');
END;

CREATE TABLE IF NOT EXISTS template_core_research_local_recovery_observations_v1 (
    observation_id TEXT PRIMARY KEY,
    execution_id TEXT NOT NULL,
    workspace_id TEXT NOT NULL,
    observed_version INTEGER NOT NULL CHECK(observed_version>=1),
    probe_outcome TEXT NOT NULL CHECK(probe_outcome IN (
      'not_released','present','absent','mismatch','unavailable'
    )),
    decision TEXT NOT NULL CHECK(decision IN (
      'quarantined','identity_reclaimed','deferred'
    )),
    expected_identity_hash TEXT,
    observed_identity_hash TEXT,
    detail_code TEXT NOT NULL,
    created_at TEXT NOT NULL,
    UNIQUE(execution_id,observed_version,probe_outcome,decision),
    FOREIGN KEY(execution_id)
      REFERENCES template_core_research_local_executions_v1(execution_id),
    CHECK(expected_identity_hash IS NULL OR length(expected_identity_hash)=64),
    CHECK(observed_identity_hash IS NULL OR length(observed_identity_hash)=64)
);

CREATE TRIGGER IF NOT EXISTS trg_template_core_research_local_recovery_no_update
BEFORE UPDATE ON template_core_research_local_recovery_observations_v1
BEGIN
    SELECT RAISE(ABORT, 'Research local recovery observation is immutable');
END;

CREATE TRIGGER IF NOT EXISTS trg_template_core_research_local_recovery_no_delete
BEFORE DELETE ON template_core_research_local_recovery_observations_v1
BEGIN
    SELECT RAISE(ABORT, 'Research local recovery observation is append-only');
END;

CREATE TABLE IF NOT EXISTS template_core_research_local_supervisor_bindings_v1 (
    execution_id TEXT PRIMARY KEY,
    workspace_id TEXT NOT NULL,
    supervisor_id TEXT NOT NULL,
    supervisor_epoch TEXT NOT NULL,
    key_id TEXT NOT NULL,
    key_fingerprint_sha256 TEXT NOT NULL,
    capability_hash TEXT NOT NULL,
    bound_execution_version INTEGER NOT NULL CHECK(bound_execution_version>=1),
    bound_at TEXT NOT NULL,
    FOREIGN KEY(execution_id)
      REFERENCES template_core_research_local_executions_v1(execution_id),
    CHECK(length(key_fingerprint_sha256)=64),
    CHECK(length(capability_hash)=64)
);

CREATE TRIGGER IF NOT EXISTS trg_template_core_research_local_supervisor_binding_no_update
BEFORE UPDATE ON template_core_research_local_supervisor_bindings_v1
BEGIN
    SELECT RAISE(ABORT, 'Research local supervisor binding is immutable');
END;

CREATE TRIGGER IF NOT EXISTS trg_template_core_research_local_supervisor_binding_no_delete
BEFORE DELETE ON template_core_research_local_supervisor_bindings_v1
BEGIN
    SELECT RAISE(ABORT, 'Research local supervisor binding is append-only');
END;

CREATE TABLE IF NOT EXISTS template_core_research_local_supervisor_terminals_v1 (
    execution_id TEXT PRIMARY KEY,
    workspace_id TEXT NOT NULL,
    envelope_json TEXT NOT NULL,
    envelope_hash TEXT NOT NULL UNIQUE,
    verification_json TEXT NOT NULL,
    verification_hash TEXT NOT NULL,
    consumed_at TEXT NOT NULL,
    FOREIGN KEY(execution_id)
      REFERENCES template_core_research_local_executions_v1(execution_id),
    CHECK(length(envelope_hash)=64),
    CHECK(length(verification_hash)=64)
);

CREATE TRIGGER IF NOT EXISTS trg_template_core_research_local_supervisor_terminal_no_update
BEFORE UPDATE ON template_core_research_local_supervisor_terminals_v1
BEGIN
    SELECT RAISE(ABORT, 'Research local supervisor terminal provenance is immutable');
END;

CREATE TRIGGER IF NOT EXISTS trg_template_core_research_local_supervisor_terminal_no_delete
BEFORE DELETE ON template_core_research_local_supervisor_terminals_v1
BEGIN
    SELECT RAISE(ABORT, 'Research local supervisor terminal provenance is append-only');
END;

CREATE TABLE IF NOT EXISTS template_core_research_memory_candidates_v1 (
    memory_id TEXT PRIMARY KEY,
    workspace_id TEXT NOT NULL,
    project_id TEXT NOT NULL,
    task_id TEXT NOT NULL,
    run_id TEXT NOT NULL,
    actor_id TEXT NOT NULL,
    memory_type TEXT NOT NULL,
    canonical_text TEXT NOT NULL,
    canonical_text_sha256 TEXT NOT NULL,
    source_artifact_id TEXT NOT NULL,
    source_artifact_sha256 TEXT NOT NULL,
    confidence REAL NOT NULL,
    review_status TEXT NOT NULL CHECK(review_status='candidate'),
    ttl_review_due_at TEXT NOT NULL,
    idempotency_key TEXT NOT NULL,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL,
    value_hash TEXT NOT NULL,
    UNIQUE(workspace_id,idempotency_key)
);

CREATE TABLE IF NOT EXISTS template_core_research_artifact_content_v1 (
    workspace_id TEXT NOT NULL,
    project_id TEXT NOT NULL,
    task_id TEXT NOT NULL,
    run_id TEXT NOT NULL,
    artifact_id TEXT NOT NULL,
    media_type TEXT NOT NULL,
    encoding TEXT NOT NULL CHECK(encoding='utf-8'),
    content_blob BLOB NOT NULL,
    content_sha256 TEXT NOT NULL CHECK(length(content_sha256)=64),
    size_bytes INTEGER NOT NULL
      CHECK(size_bytes>=1 AND size_bytes<=1048576),
    ingested_at TEXT NOT NULL,
    PRIMARY KEY(workspace_id,project_id,artifact_id),
    CHECK(size_bytes=length(content_blob)),
    FOREIGN KEY(workspace_id,project_id)
      REFERENCES template_core_projects_v1(workspace_id,project_id)
);

CREATE TRIGGER IF NOT EXISTS trg_template_core_research_artifact_content_no_update
BEFORE UPDATE ON template_core_research_artifact_content_v1
BEGIN
    SELECT RAISE(ABORT, 'Research artifact content is append-only');
END;

CREATE TRIGGER IF NOT EXISTS trg_template_core_research_artifact_content_no_delete
BEFORE DELETE ON template_core_research_artifact_content_v1
BEGIN
    SELECT RAISE(ABORT, 'Research artifact content is append-only');
END;

CREATE TABLE IF NOT EXISTS template_core_research_runtime_output_commits_v1 (
    idempotency_key TEXT PRIMARY KEY CHECK(length(idempotency_key)<=128),
    runtime_request_id TEXT NOT NULL,
    runtime_receipt_id TEXT NOT NULL,
    runtime_receipt_hash TEXT NOT NULL CHECK(length(runtime_receipt_hash)=64),
    workspace_id TEXT NOT NULL,
    project_id TEXT NOT NULL,
    task_id TEXT NOT NULL,
    plan_id TEXT NOT NULL,
    run_id TEXT NOT NULL,
    agent_id TEXT NOT NULL,
    role TEXT NOT NULL,
    output_ref TEXT NOT NULL,
    artifact_id TEXT NOT NULL,
    media_type TEXT NOT NULL CHECK(media_type='application/json'),
    content_sha256 TEXT NOT NULL CHECK(length(content_sha256)=64),
    size_bytes INTEGER NOT NULL CHECK(size_bytes>=1 AND size_bytes<=1048576),
    output_schema_version TEXT NOT NULL,
    output_schema_hash TEXT NOT NULL CHECK(length(output_schema_hash)=64),
    structured_output_hash TEXT NOT NULL CHECK(length(structured_output_hash)=64),
    domain_kind TEXT NOT NULL CHECK(domain_kind='runtime_output'),
    domain_record_id TEXT NOT NULL,
    domain_version INTEGER NOT NULL CHECK(domain_version=1),
    domain_value_hash TEXT NOT NULL CHECK(length(domain_value_hash)=64),
    domain_history_hash TEXT NOT NULL CHECK(length(domain_history_hash)=64),
    domain_receipt_hash TEXT NOT NULL CHECK(length(domain_receipt_hash)=64),
    domain_receipt_json TEXT NOT NULL,
    event_id TEXT NOT NULL UNIQUE,
    event_hash TEXT NOT NULL CHECK(length(event_hash)=64),
    outbox_receipt_hash TEXT NOT NULL CHECK(length(outbox_receipt_hash)=64),
    outbox_receipt_json TEXT NOT NULL,
    commit_receipt_hash TEXT NOT NULL UNIQUE CHECK(length(commit_receipt_hash)=64),
    receipt_json TEXT NOT NULL,
    committed_at TEXT NOT NULL,
    UNIQUE(runtime_request_id,runtime_receipt_hash),
    UNIQUE(workspace_id,project_id,artifact_id),
    FOREIGN KEY(runtime_receipt_id)
      REFERENCES template_core_research_runtime_attestations_v1(runtime_receipt_id),
    FOREIGN KEY(workspace_id,project_id,artifact_id)
      REFERENCES template_core_research_artifact_content_v1(
        workspace_id,project_id,artifact_id
      ),
    FOREIGN KEY(workspace_id,project_id)
      REFERENCES template_core_projects_v1(workspace_id,project_id)
);

CREATE TRIGGER IF NOT EXISTS trg_template_core_research_runtime_output_commits_no_update
BEFORE UPDATE ON template_core_research_runtime_output_commits_v1
BEGIN
    SELECT RAISE(ABORT, 'Research runtime output commits are immutable');
END;

CREATE TRIGGER IF NOT EXISTS trg_template_core_research_runtime_output_commits_no_delete
BEFORE DELETE ON template_core_research_runtime_output_commits_v1
BEGIN
    SELECT RAISE(ABORT, 'Research runtime output commits are append-only');
END;

CREATE TABLE IF NOT EXISTS template_core_research_literature_searches_v1 (
    request_hash TEXT PRIMARY KEY CHECK(length(request_hash)=64),
    workspace_id TEXT NOT NULL,
    project_id TEXT NOT NULL,
    task_id TEXT NOT NULL,
    plan_id TEXT NOT NULL,
    run_id TEXT NOT NULL,
    actor_id TEXT NOT NULL,
    results_hash TEXT NOT NULL CHECK(length(results_hash)=64),
    idempotency_key TEXT NOT NULL,
    artifact_refs_json TEXT NOT NULL,
    receipt_json TEXT NOT NULL,
    committed_at TEXT NOT NULL,
    UNIQUE(workspace_id,idempotency_key),
    FOREIGN KEY(workspace_id,project_id)
      REFERENCES template_core_projects_v1(workspace_id,project_id)
);

CREATE TRIGGER IF NOT EXISTS trg_template_core_research_literature_searches_no_update
BEFORE UPDATE ON template_core_research_literature_searches_v1
BEGIN
    SELECT RAISE(ABORT, 'Research literature search receipts are append-only');
END;

CREATE TRIGGER IF NOT EXISTS trg_template_core_research_literature_searches_no_delete
BEFORE DELETE ON template_core_research_literature_searches_v1
BEGIN
    SELECT RAISE(ABORT, 'Research literature search receipts are append-only');
END;

CREATE TABLE IF NOT EXISTS template_core_research_bdci_packages_v1 (
    package_id TEXT PRIMARY KEY,
    workspace_id TEXT NOT NULL,
    project_id TEXT NOT NULL,
    task_id TEXT NOT NULL,
    plan_id TEXT NOT NULL,
    run_id TEXT NOT NULL,
    operation_request_hash TEXT NOT NULL UNIQUE,
    schema_version TEXT NOT NULL
      CHECK(schema_version='bdci-2026-submission/v1'),
    source_reference_hash TEXT NOT NULL CHECK(length(source_reference_hash)=64),
    evidence_chain_hash TEXT NOT NULL CHECK(length(evidence_chain_hash)=64),
    manifest_json TEXT NOT NULL,
    package_hash TEXT NOT NULL CHECK(length(package_hash)=64),
    entry_count INTEGER NOT NULL CHECK(entry_count=6),
    total_size_bytes INTEGER NOT NULL
      CHECK(total_size_bytes>=1 AND total_size_bytes<=4194304),
    materialized_at TEXT NOT NULL,
    FOREIGN KEY(workspace_id,project_id)
      REFERENCES template_core_projects_v1(workspace_id,project_id)
);

CREATE TRIGGER IF NOT EXISTS trg_template_core_research_bdci_packages_no_update
BEFORE UPDATE ON template_core_research_bdci_packages_v1
BEGIN
    SELECT RAISE(ABORT, 'Research BDCI packages are append-only');
END;

CREATE TRIGGER IF NOT EXISTS trg_template_core_research_bdci_packages_no_delete
BEFORE DELETE ON template_core_research_bdci_packages_v1
BEGIN
    SELECT RAISE(ABORT, 'Research BDCI packages are append-only');
END;

CREATE TABLE IF NOT EXISTS template_core_research_bdci_package_entries_v1 (
    package_id TEXT NOT NULL,
    path TEXT NOT NULL,
    media_type TEXT NOT NULL,
    content_blob BLOB NOT NULL,
    content_sha256 TEXT NOT NULL CHECK(length(content_sha256)=64),
    size_bytes INTEGER NOT NULL CHECK(size_bytes>=1),
    source_artifact_id TEXT,
    PRIMARY KEY(package_id,path),
    CHECK(size_bytes=length(content_blob)),
    FOREIGN KEY(package_id)
      REFERENCES template_core_research_bdci_packages_v1(package_id)
);

CREATE TRIGGER IF NOT EXISTS trg_template_core_research_bdci_package_entries_no_update
BEFORE UPDATE ON template_core_research_bdci_package_entries_v1
BEGIN
    SELECT RAISE(ABORT, 'Research BDCI package entries are append-only');
END;

CREATE TRIGGER IF NOT EXISTS trg_template_core_research_bdci_package_entries_no_delete
BEFORE DELETE ON template_core_research_bdci_package_entries_v1
BEGIN
    SELECT RAISE(ABORT, 'Research BDCI package entries are append-only');
END;

CREATE TABLE IF NOT EXISTS template_core_research_migration_backups_v1 (
    backup_receipt_id TEXT PRIMARY KEY,
    request_hash TEXT NOT NULL UNIQUE CHECK(length(request_hash)=64),
    workspace_id TEXT NOT NULL,
    project_id TEXT NOT NULL,
    task_id TEXT NOT NULL,
    plan_id TEXT NOT NULL,
    run_id TEXT NOT NULL,
    actor_id TEXT NOT NULL,
    prepared_action_id TEXT NOT NULL,
    approval_id TEXT NOT NULL,
    target_version TEXT NOT NULL CHECK(target_version='1.0.0'),
    migration_ids_json TEXT NOT NULL,
    migration_ids_hash TEXT NOT NULL CHECK(length(migration_ids_hash)=64),
    source_json TEXT NOT NULL,
    source_hash TEXT NOT NULL CHECK(length(source_hash)=64),
    dry_run_hash TEXT NOT NULL CHECK(length(dry_run_hash)=64),
    backup_sha256 TEXT NOT NULL CHECK(length(backup_sha256)=64),
    record_count INTEGER NOT NULL CHECK(record_count>=0),
    receipt_json TEXT NOT NULL,
    created_at TEXT NOT NULL,
    FOREIGN KEY(workspace_id,project_id)
      REFERENCES template_core_projects_v1(workspace_id,project_id)
);

CREATE TRIGGER IF NOT EXISTS trg_template_core_research_migration_backups_no_update
BEFORE UPDATE ON template_core_research_migration_backups_v1
BEGIN
    SELECT RAISE(ABORT, 'Research migration backups are immutable');
END;

CREATE TRIGGER IF NOT EXISTS trg_template_core_research_migration_backups_no_delete
BEFORE DELETE ON template_core_research_migration_backups_v1
BEGIN
    SELECT RAISE(ABORT, 'Research migration backups are append-only');
END;

CREATE TABLE IF NOT EXISTS template_core_research_migrations_v1 (
    migration_transaction_id TEXT PRIMARY KEY,
    request_hash TEXT NOT NULL UNIQUE CHECK(length(request_hash)=64),
    backup_receipt_id TEXT NOT NULL UNIQUE,
    workspace_id TEXT NOT NULL,
    project_id TEXT NOT NULL,
    task_id TEXT NOT NULL,
    plan_id TEXT NOT NULL,
    run_id TEXT NOT NULL,
    actor_id TEXT NOT NULL,
    target_version TEXT NOT NULL CHECK(target_version='1.0.0'),
    migration_ids_json TEXT NOT NULL,
    migration_ids_hash TEXT NOT NULL CHECK(length(migration_ids_hash)=64),
    migration_checksum TEXT NOT NULL CHECK(length(migration_checksum)=64),
    source_hash TEXT NOT NULL CHECK(length(source_hash)=64),
    dry_run_hash TEXT NOT NULL CHECK(length(dry_run_hash)=64),
    backup_sha256 TEXT NOT NULL CHECK(length(backup_sha256)=64),
    prepared_action_id TEXT NOT NULL UNIQUE,
    approval_id TEXT NOT NULL UNIQUE,
    execution_lease_id TEXT NOT NULL UNIQUE,
    authorization_receipt_hash TEXT NOT NULL CHECK(length(authorization_receipt_hash)=64),
    record_count INTEGER NOT NULL CHECK(record_count>=0),
    bindings_hash TEXT NOT NULL CHECK(length(bindings_hash)=64),
    readback_hash TEXT NOT NULL CHECK(length(readback_hash)=64),
    receipt_json TEXT NOT NULL,
    committed_at TEXT NOT NULL,
    FOREIGN KEY(backup_receipt_id)
      REFERENCES template_core_research_migration_backups_v1(backup_receipt_id),
    FOREIGN KEY(workspace_id,request_hash)
      REFERENCES template_core_research_execution_authorizations_v1(workspace_id,request_hash)
);

CREATE TRIGGER IF NOT EXISTS trg_template_core_research_migrations_no_update
BEFORE UPDATE ON template_core_research_migrations_v1
BEGIN
    SELECT RAISE(ABORT, 'Research migrations are immutable');
END;

CREATE TRIGGER IF NOT EXISTS trg_template_core_research_migrations_no_delete
BEFORE DELETE ON template_core_research_migrations_v1
BEGIN
    SELECT RAISE(ABORT, 'Research migrations are append-only');
END;

CREATE TABLE IF NOT EXISTS template_core_research_migration_record_bindings_v1 (
    migration_transaction_id TEXT NOT NULL,
    source_kind TEXT NOT NULL,
    source_record_id TEXT NOT NULL,
    source_hash TEXT NOT NULL CHECK(length(source_hash)=64),
    target_kind TEXT NOT NULL,
    target_record_id TEXT NOT NULL,
    applied_version INTEGER NOT NULL CHECK(applied_version>=1),
    applied_value_hash TEXT NOT NULL CHECK(length(applied_value_hash)=64),
    record_receipt_hash TEXT NOT NULL CHECK(length(record_receipt_hash)=64),
    PRIMARY KEY(migration_transaction_id,target_kind,target_record_id),
    UNIQUE(migration_transaction_id,source_kind,source_record_id),
    FOREIGN KEY(migration_transaction_id)
      REFERENCES template_core_research_migrations_v1(migration_transaction_id)
);

CREATE TRIGGER IF NOT EXISTS trg_template_core_research_migration_bindings_no_update
BEFORE UPDATE ON template_core_research_migration_record_bindings_v1
BEGIN
    SELECT RAISE(ABORT, 'Research migration record bindings are immutable');
END;

CREATE TRIGGER IF NOT EXISTS trg_template_core_research_migration_bindings_no_delete
BEFORE DELETE ON template_core_research_migration_record_bindings_v1
BEGIN
    SELECT RAISE(ABORT, 'Research migration record bindings are append-only');
END;

CREATE TABLE IF NOT EXISTS template_core_research_migration_restores_v1 (
    restore_transaction_id TEXT PRIMARY KEY,
    request_hash TEXT NOT NULL UNIQUE CHECK(length(request_hash)=64),
    migration_transaction_id TEXT NOT NULL UNIQUE,
    backup_receipt_id TEXT NOT NULL UNIQUE,
    workspace_id TEXT NOT NULL,
    project_id TEXT NOT NULL,
    task_id TEXT NOT NULL,
    plan_id TEXT NOT NULL,
    run_id TEXT NOT NULL,
    actor_id TEXT NOT NULL,
    mode TEXT NOT NULL CHECK(mode IN ('rollback','restore')),
    prepared_action_id TEXT NOT NULL UNIQUE,
    approval_id TEXT NOT NULL UNIQUE,
    execution_lease_id TEXT NOT NULL UNIQUE,
    authorization_receipt_hash TEXT NOT NULL CHECK(length(authorization_receipt_hash)=64),
    archive_bindings_hash TEXT NOT NULL CHECK(length(archive_bindings_hash)=64),
    readback_hash TEXT NOT NULL CHECK(length(readback_hash)=64),
    receipt_json TEXT NOT NULL,
    restored_at TEXT NOT NULL,
    FOREIGN KEY(migration_transaction_id)
      REFERENCES template_core_research_migrations_v1(migration_transaction_id),
    FOREIGN KEY(backup_receipt_id)
      REFERENCES template_core_research_migration_backups_v1(backup_receipt_id),
    FOREIGN KEY(workspace_id,request_hash)
      REFERENCES template_core_research_execution_authorizations_v1(workspace_id,request_hash)
);

CREATE TRIGGER IF NOT EXISTS trg_template_core_research_migration_restores_no_update
BEFORE UPDATE ON template_core_research_migration_restores_v1
BEGIN
    SELECT RAISE(ABORT, 'Research migration restores are immutable');
END;

CREATE TRIGGER IF NOT EXISTS trg_template_core_research_migration_restores_no_delete
BEFORE DELETE ON template_core_research_migration_restores_v1
BEGIN
    SELECT RAISE(ABORT, 'Research migration restores are append-only');
END;

CREATE TABLE IF NOT EXISTS template_domain_records_v1 (
    workspace_id TEXT NOT NULL,
    project_id TEXT NOT NULL,
    namespace TEXT NOT NULL,
    kind TEXT NOT NULL,
    record_id TEXT NOT NULL,
    version INTEGER NOT NULL,
    value_json TEXT NOT NULL,
    value_hash TEXT NOT NULL,
    idempotency_key TEXT,
    updated_at TEXT NOT NULL,
    PRIMARY KEY(workspace_id,project_id,namespace,kind,record_id),
    FOREIGN KEY(workspace_id,project_id)
      REFERENCES template_core_projects_v1(workspace_id,project_id)
);

CREATE TABLE IF NOT EXISTS template_domain_record_history_v1 (
    workspace_id TEXT NOT NULL,
    project_id TEXT NOT NULL,
    namespace TEXT NOT NULL,
    kind TEXT NOT NULL,
    record_id TEXT NOT NULL,
    version INTEGER NOT NULL CHECK(version >= 1),
    anchor_type TEXT NOT NULL
      CHECK(anchor_type IN ('genesis','legacy_snapshot','revision')),
    value_json TEXT NOT NULL,
    value_hash TEXT NOT NULL,
    previous_history_hash TEXT NOT NULL,
    history_hash TEXT NOT NULL,
    audit_id TEXT,
    receipt_json TEXT,
    updated_at TEXT NOT NULL,
    PRIMARY KEY(workspace_id,project_id,namespace,kind,record_id,version),
    UNIQUE(history_hash)
);

CREATE TRIGGER IF NOT EXISTS trg_template_domain_record_history_no_update
BEFORE UPDATE ON template_domain_record_history_v1
BEGIN
    SELECT RAISE(ABORT, 'Research record history is append-only');
END;

CREATE TRIGGER IF NOT EXISTS trg_template_domain_record_history_no_delete
BEFORE DELETE ON template_domain_record_history_v1
BEGIN
    SELECT RAISE(ABORT, 'Research record history is append-only');
END;

CREATE TABLE IF NOT EXISTS template_domain_outbox_v1 (
    event_id TEXT PRIMARY KEY,
    workspace_id TEXT NOT NULL,
    project_id TEXT NOT NULL,
    namespace TEXT NOT NULL,
    event_hash TEXT NOT NULL,
    event_json TEXT NOT NULL,
    status TEXT NOT NULL DEFAULT 'pending'
      CHECK(status IN ('pending','claimed','delivered','dead_letter')),
    created_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS template_domain_record_idempotency_v1 (
    workspace_id TEXT NOT NULL,
    project_id TEXT NOT NULL,
    namespace TEXT NOT NULL,
    kind TEXT NOT NULL,
    record_id TEXT NOT NULL,
    idempotency_key TEXT NOT NULL,
    value_hash TEXT NOT NULL,
    version INTEGER NOT NULL,
    receipt_json TEXT NOT NULL,
    PRIMARY KEY(workspace_id,project_id,namespace,kind,record_id,idempotency_key)
);

CREATE TABLE IF NOT EXISTS template_research_operations_v1 (
    request_hash TEXT PRIMARY KEY,
    workspace_id TEXT NOT NULL,
    project_id TEXT NOT NULL,
    run_id TEXT NOT NULL,
    operation TEXT NOT NULL,
    idempotency_key TEXT NOT NULL,
    request_json TEXT NOT NULL,
    status TEXT NOT NULL CHECK(status IN ('executing','committed','uncertain','reconciling')),
    owner_token TEXT,
    owner_lease_expires_at TEXT,
    staged_result_json TEXT,
    staged_result_hash TEXT,
    result_json TEXT,
    receipt_json TEXT,
    prepared_at TEXT NOT NULL,
    committed_at TEXT,
    UNIQUE(workspace_id,operation,idempotency_key)
);
"""


def migrate_research_memory_candidate_hashes_v1(conn: sqlite3.Connection) -> None:
    """Upgrade provisional memory candidates without requiring signing authority."""
    columns = {
        row["name"]
        for row in conn.execute(
            "PRAGMA table_info(template_core_research_memory_candidates_v1)"
        ).fetchall()
    }
    missing = {"canonical_text_sha256", "value_hash"} - columns
    if not missing:
        return
    conn.execute("SAVEPOINT migrate_research_memory_candidate_hashes_v1")
    try:
        for column in sorted(missing):
            conn.execute(
                f"ALTER TABLE template_core_research_memory_candidates_v1 ADD COLUMN {column} TEXT"
            )
        rows = conn.execute(
            "SELECT * FROM template_core_research_memory_candidates_v1"
        ).fetchall()
        for row in rows:
            candidate = dict(row)
            candidate["canonical_text_sha256"] = hashlib.sha256(
                str(candidate["canonical_text"]).encode("utf-8")
            ).hexdigest()
            unsigned = {
                key: candidate[key]
                for key in (
                    "memory_id", "workspace_id", "project_id", "task_id",
                    "run_id", "actor_id", "idempotency_key", "memory_type",
                    "canonical_text", "canonical_text_sha256",
                    "source_artifact_id", "source_artifact_sha256", "confidence",
                    "review_status", "ttl_review_due_at", "created_at", "updated_at",
                )
            }
            conn.execute(
                """UPDATE template_core_research_memory_candidates_v1
                   SET canonical_text_sha256=?,value_hash=? WHERE memory_id=?""",
                (
                    candidate["canonical_text_sha256"],
                    canonical_hash(unsigned),
                    candidate["memory_id"],
                ),
            )
        conn.execute("RELEASE SAVEPOINT migrate_research_memory_candidate_hashes_v1")
    except Exception:
        conn.execute("ROLLBACK TO SAVEPOINT migrate_research_memory_candidate_hashes_v1")
        conn.execute("RELEASE SAVEPOINT migrate_research_memory_candidate_hashes_v1")
        raise


def validate_research_runtime_output_attestation_schema_v1(
    conn: sqlite3.Connection,
) -> None:
    """Reject a pre-existing partial table that CREATE IF NOT EXISTS hid."""

    expected_columns = {
        "runtime_receipt_id", "runtime_request_id", "request_hash",
        "runtime_receipt_hash", "runtime_receipt_document_hash",
        "workspace_id", "project_id", "task_id", "plan_id", "run_id",
        "agent_id", "role", "output_ref", "artifact_id", "media_type",
        "content_sha256", "size_bytes", "artifact_created_at",
        "content_ingested_at", "output_schema_version", "output_schema_hash",
        "structured_output_hash", "attestation_receipt_hash", "receipt_json",
        "attested_at",
    }
    observed_columns = {
        str(row[1])
        for row in conn.execute(
            "PRAGMA table_info(template_core_research_runtime_output_attestations_v1)"
        ).fetchall()
    }
    triggers = {
        str(row[0])
        for row in conn.execute(
            """SELECT name FROM sqlite_master WHERE type='trigger'
               AND tbl_name='template_core_research_runtime_output_attestations_v1'"""
        ).fetchall()
    }
    if observed_columns != expected_columns or triggers != {
        "trg_template_core_research_runtime_output_attestations_no_update",
        "trg_template_core_research_runtime_output_attestations_no_delete",
    }:
        raise RuntimeError("Research runtime output attestation schema is incomplete")


def validate_research_runtime_resume_attestation_schema_v1(
    conn: sqlite3.Connection,
) -> None:
    expected_columns = {
        "runtime_receipt_id", "runtime_request_id", "checkpoint_ref",
        "action_hash", "runtime_receipt_hash", "runtime_receipt_document_hash",
        "approval_id", "prepared_action_id", "state", "output_ref",
        "output_committed", "outbox_receipt_hash",
        "output_attestation_receipt_hash", "runtime_output_commit_receipt_hash",
        "attestation_receipt_hash", "receipt_json", "attested_at",
    }
    observed = {
        str(row[1])
        for row in conn.execute(
            "PRAGMA table_info(template_core_research_runtime_resume_attestations_v1)"
        ).fetchall()
    }
    triggers = {
        str(row[0])
        for row in conn.execute(
            """SELECT name FROM sqlite_master WHERE type='trigger'
               AND tbl_name='template_core_research_runtime_resume_attestations_v1'"""
        ).fetchall()
    }
    if observed != expected_columns or triggers != {
        "trg_template_core_research_runtime_resume_attestations_no_update",
        "trg_template_core_research_runtime_resume_attestations_no_delete",
    }:
        raise RuntimeError("Research runtime resume attestation schema is incomplete")


def validate_research_runtime_resume_authorization_schema_v1(
    conn: sqlite3.Connection,
) -> None:
    expected_columns = {
        "runtime_request_id", "request_hash", "checkpoint_ref", "action_hash",
        "resume_intent_token", "approval_id", "prepared_action_id",
        "workspace_id", "project_id", "task_id", "plan_id", "run_id",
        "agent_id", "approval_expires_at", "prepared_action_expires_at",
        "consumed_at", "authorization_receipt_hash", "receipt_json",
    }
    observed = {
        str(row[1])
        for row in conn.execute(
            "PRAGMA table_info(template_core_research_runtime_resume_authorizations_v1)"
        ).fetchall()
    }
    triggers = {
        str(row[0])
        for row in conn.execute(
            """SELECT name FROM sqlite_master WHERE type='trigger'
               AND tbl_name='template_core_research_runtime_resume_authorizations_v1'"""
        ).fetchall()
    }
    if observed != expected_columns or triggers != {
        "trg_template_core_research_runtime_resume_authorizations_no_update",
        "trg_template_core_research_runtime_resume_authorizations_no_delete",
    }:
        raise RuntimeError(
            "Research runtime resume authorization schema is incomplete"
        )


def validate_research_runtime_dispatch_authorization_schema_v1(
    conn: sqlite3.Connection,
) -> None:
    expected_columns = {
        "runtime_request_id", "request_hash", "start_intent_token",
        "operation_request_hash", "operation_idempotency_key",
        "workspace_id", "project_id", "task_id", "plan_id", "run_id",
        "actor_id", "agent_id", "input_event_id", "input_event_hash",
        "input_event_type", "input_ref", "input_artifact_id",
        "input_artifact_sha256", "role", "profile_id", "team_id",
        "provider", "model", "policy_hash", "output_schema_version",
        "output_schema_hash", "approval_id", "prepared_action_id",
        "action_hash", "permission_receipt_hash", "approval_expires_at",
        "prepared_action_expires_at",
        "consumed_at", "authorization_receipt_hash", "receipt_json",
    }
    observed = {
        str(row[1])
        for row in conn.execute(
            "PRAGMA table_info(template_core_research_runtime_dispatch_authorizations_v1)"
        ).fetchall()
    }
    triggers = {
        str(row[0])
        for row in conn.execute(
            """SELECT name FROM sqlite_master WHERE type='trigger'
               AND tbl_name='template_core_research_runtime_dispatch_authorizations_v1'"""
        ).fetchall()
    }
    if observed != expected_columns or triggers != {
        "trg_template_core_research_runtime_dispatch_authorizations_no_update",
        "trg_template_core_research_runtime_dispatch_authorizations_no_delete",
    }:
        raise RuntimeError(
            "Research runtime dispatch authorization schema is incomplete"
        )


def validate_research_attempt_dispatch_authorization_schema_v1(
    conn: sqlite3.Connection,
) -> None:
    expected_columns = {
        "operation_request_hash", "workspace_id", "project_id", "task_id",
        "plan_id", "run_id", "actor_id", "attempt_id", "trial_id",
        "executor", "compute_target_id", "attempt_version",
        "attempt_value_hash", "attempt_history_hash", "trial_version",
        "trial_value_hash", "trial_history_hash", "admission_receipt_hash",
        "authorization_receipt_hash", "execution_lease_id", "launch_spec_json",
        "launch_spec_hash", "receipt_json", "authorized_at",
        "gateway_audience", "gateway_origin_hash", "gateway_signer_key_id",
        "gateway_signer_fingerprint",
    }
    observed = {
        str(row[1])
        for row in conn.execute(
            "PRAGMA table_info(template_core_research_attempt_dispatch_authorizations_v1)"
        ).fetchall()
    }
    triggers = {
        str(row[0])
        for row in conn.execute(
            """SELECT name FROM sqlite_master WHERE type='trigger'
               AND tbl_name='template_core_research_attempt_dispatch_authorizations_v1'"""
        ).fetchall()
    }
    if observed != expected_columns or triggers != {
        "trg_template_core_research_attempt_dispatch_auth_no_update",
        "trg_template_core_research_attempt_dispatch_auth_no_delete",
    }:
        raise RuntimeError(
            "Research Attempt dispatch authorization schema is incomplete"
        )


class ResearchCoreAdapter:
    """Concrete C0-owned implementation of Research persistence authority."""

    def __init__(
        self,
        conn: sqlite3.Connection,
        *,
        issuer: CoreReceiptIssuer,
        receipt_verifier: CoreReceiptVerifier | None = None,
    ) -> None:
        self.conn = conn
        self.conn.row_factory = sqlite3.Row
        self.issuer = issuer
        self.receipt_verifier = receipt_verifier or getattr(
            issuer, "receipt_verifier", None,
        )

    @classmethod
    def artifact_content_port(cls, conn: sqlite3.Connection) -> "ResearchCoreAdapter":
        """Build the receipt-free Artifact content ingestion/readback port.

        This deliberately bypasses ``__init__`` so receipt-authority methods
        fail closed with no ``issuer`` attribute instead of accepting a forged
        or nullable issuer.  Only the bounded content and scope methods are
        valid on this narrowly composed port.
        """

        port = cls.__new__(cls)
        port.conn = conn
        port.conn.row_factory = sqlite3.Row
        return port

    def initialize(self) -> None:
        self.conn.executescript(CORE_RECEIPT_AUDIT_SCHEMA_SQL)
        migrate_research_local_execution_schema_v1(self.conn)
        self.conn.executescript(RESEARCH_CORE_SCHEMA_SQL)
        validate_research_runtime_output_attestation_schema_v1(self.conn)
        validate_research_runtime_resume_attestation_schema_v1(self.conn)
        validate_research_runtime_resume_authorization_schema_v1(self.conn)
        validate_research_runtime_dispatch_authorization_schema_v1(self.conn)
        validate_research_attempt_dispatch_authorization_schema_v1(self.conn)
        self._migrate_research_memory_candidate_hashes_v1()
        self._migrate_research_operations_v1()
        self._migrate_domain_record_history_schema_v1()
        self._migrate_domain_record_history_v1()
        self._validate_all_domain_record_histories_v1()

    def verify_runtime_receipt_readback(
        self,
        *,
        request: Any,
        receipt: Mapping[str, Any],
        role: str,
        expected_output_schema_version: str,
        expected_output_schema: Mapping[str, Any],
        request_hash: str,
    ) -> Mapping[str, Any]:
        """Lock, verify, sign, persist, and read back one runtime attestation.

        The outer scope deliberately starts before even checking whether the
        runtime tables exist.  On a top-level call this is ``BEGIN IMMEDIATE``,
        preventing another SQLite writer from changing the runtime chain after
        validation but before Core signs it.  A caller-owned transaction is
        preserved through the standard savepoint path and is never committed
        here.
        """

        failure_code = "research.runtime_receipt_unverified"
        try:
            with _transaction_scope(
                self.conn, "research_runtime_receipt_attestation", immediate=True,
            ):
                # ``_transaction_scope`` cannot issue BEGIN IMMEDIATE inside a
                # caller-owned transaction.  A zero-row write upgrades such a
                # deferred transaction to a writer before any runtime read;
                # failure to reserve the writer is fail-closed by this method.
                self.conn.execute(
                    """UPDATE template_core_research_runtime_attestations_v1
                       SET runtime_receipt_id=runtime_receipt_id WHERE 0"""
                )
                return self._verify_runtime_receipt_readback_locked(
                    request=request,
                    receipt=receipt,
                    role=role,
                    expected_output_schema_version=expected_output_schema_version,
                    expected_output_schema=expected_output_schema,
                    request_hash=request_hash,
                )
        except ResearchError:
            raise
        except (KeyError, IndexError, TypeError, ValueError, sqlite3.Error) as exc:
            raise ResearchError(
                failure_code,
                "MIS Core could not verify the exact runtime request/receipt chain",
            ) from exc

    def _verify_runtime_receipt_readback_locked(
        self,
        *,
        request: Any,
        receipt: Mapping[str, Any],
        role: str,
        expected_output_schema_version: str,
        expected_output_schema: Mapping[str, Any],
        request_hash: str,
    ) -> Mapping[str, Any]:
        """Attest one exact same-database runtime request/receipt chain.

        Runtime receipts are provider lifecycle facts, not Core authority by
        themselves.  This method independently reconstructs the canonical v2
        hashes from the persisted runtime tables, verifies the complete
        append chain, and only then appends a Core-signed attestation.  The
        target may be a historical receipt because lifecycle-state evidence is
        independently useful, but every later revision must also form a valid
        chain and the supplied document must exactly match its persisted row.
        Replay returns the exact stored envelope after re-verifying both its
        signature and canonical Audit anchor.
        """

        try:
            runtime_tables = {
                str(row[0])
                for row in self.conn.execute(
                    """SELECT name FROM sqlite_master WHERE type='table'
                       AND name IN (
                         'template_runtime_requests_v1',
                         'template_runtime_receipts_v1'
                       )"""
                ).fetchall()
            }
            if runtime_tables != {
                "template_runtime_requests_v1", "template_runtime_receipts_v1",
            }:
                raise ValueError("runtime request/receipt tables are unavailable")
            if not isinstance(receipt, Mapping) or not isinstance(
                expected_output_schema, Mapping
            ):
                raise ValueError("runtime attestation inputs must be mappings")
            if not isinstance(role, str) or re.fullmatch(
                r"[a-z][a-z0-9_]{0,63}", role
            ) is None:
                raise ValueError("runtime role is invalid")
            # Import lazily so Core initialization has no domain-runtime import
            # cycle, while verification still binds the frozen, executable team
            # contract rather than trusting caller-supplied role/schema pairs.
            from templates.research_lab.runtime_team import (
                DEFAULT_TEAM,
                RESEARCH_OUTPUT_SCHEMAS,
            )

            role_steps = [step for step in DEFAULT_TEAM if step.role == role]
            if len(role_steps) != 1:
                raise ValueError("runtime role is not in the frozen Research team")
            frozen_schema_version = role_steps[0].output_schema
            frozen_schema = RESEARCH_OUTPUT_SCHEMAS.get(frozen_schema_version)
            if (
                frozen_schema is None
                or expected_output_schema_version != frozen_schema_version
                or _canonical_json_object(expected_output_schema)
                != _canonical_json_object(frozen_schema)
            ):
                raise ValueError("runtime role output schema binding changed")
            request_document = _runtime_request_document(request)
            if request_hash != canonical_hash(request_document):
                raise ValueError("runtime request document hash changed")
            request_row = self.conn.execute(
                "SELECT * FROM template_runtime_requests_v1 WHERE runtime_request_id=?",
                (request_document["runtime_request_id"],),
            ).fetchone()
            if request_row is None:
                raise ValueError("runtime request readback is missing")
            persisted_request = _runtime_request_document_from_row(request_row)
            persisted_request_hash = _runtime_request_hash_from_row(request_row)
            if (
                persisted_request != request_document
                or request_row["request_hash"] != persisted_request_hash
                or persisted_request_hash != request_hash
                or request_document["template_id"] != "research_lab"
                or request_document["expected_output_schema_version"]
                != expected_output_schema_version
                or request_document["expected_output_schema"]
                != _canonical_json_object(expected_output_schema)
            ):
                raise ValueError("runtime request readback binding changed")
            active_project = self.conn.execute(
                """SELECT 1 FROM template_core_projects_v1
                   WHERE workspace_id=? AND project_id=? AND status='active'""",
                (
                    request_document["workspace_id"],
                    request_document["project_id"],
                ),
            ).fetchone()
            dispatch_snapshot = self.conn.execute(
                """SELECT *
                   FROM template_core_research_runtime_dispatch_authorizations_v1
                   WHERE runtime_request_id=?""",
                (request_document["runtime_request_id"],),
            ).fetchone()
            if dispatch_snapshot is not None:
                dispatch_payload = self._runtime_dispatch_authorization_payload(
                    dispatch_snapshot
                )
                self._verify_runtime_dispatch_authorization_row(
                    dispatch_snapshot, dispatch_payload,
                )
                if (
                    dispatch_snapshot["request_hash"] != request_hash
                    or dispatch_snapshot["workspace_id"]
                    != request_document["workspace_id"]
                    or dispatch_snapshot["project_id"]
                    != request_document["project_id"]
                    or dispatch_snapshot["run_id"] != request_document["run_id"]
                    or dispatch_snapshot["agent_id"]
                    != request_document["agent_id"]
                    or dispatch_snapshot["role"] != role
                    or dispatch_snapshot["output_schema_version"]
                    != expected_output_schema_version
                    or dispatch_snapshot["output_schema_hash"]
                    != canonical_hash(expected_output_schema)
                ):
                    raise ValueError(
                        "runtime dispatch snapshot does not bind attestation"
                    )
            if active_project is None and dispatch_snapshot is None:
                raise ValueError("runtime request project is not active in Core")

            rows = self.conn.execute(
                """SELECT * FROM template_runtime_receipts_v1
                   WHERE runtime_request_id=? ORDER BY revision""",
                (request_document["runtime_request_id"],),
            ).fetchall()
            previous_hash: str | None = None
            persisted_receipt: dict[str, Any] | None = None
            for revision, row in enumerate(rows, 1):
                document = _runtime_receipt_document_from_row(row)
                if (
                    int(row["revision"]) != revision
                    or row["request_hash"] != persisted_request_hash
                    or row["previous_receipt_hash"] != previous_hash
                    or row["receipt_hash"]
                    != _runtime_receipt_hash_from_row(row, document)
                ):
                    raise ValueError("runtime receipt chain readback changed")
                if document["runtime_receipt_id"] == receipt.get(
                    "runtime_receipt_id"
                ):
                    if persisted_receipt is not None:
                        raise ValueError("runtime receipt readback is ambiguous")
                    persisted_receipt = document
                previous_hash = str(row["receipt_hash"])
            supplied_receipt = _canonical_json_object(receipt)
            if (
                persisted_receipt is None
                or persisted_receipt != supplied_receipt
                or persisted_receipt["runtime_request_id"]
                != request_document["runtime_request_id"]
                or persisted_receipt["request_hash"] != request_hash
                or persisted_receipt["provider"] != request_document["provider"]
                or persisted_receipt["model"] != request_document["model"]
                or persisted_receipt["output_schema_version"]
                != expected_output_schema_version
                or persisted_receipt["expected_output_schema"]
                != request_document["expected_output_schema"]
            ):
                raise ValueError("runtime receipt exact readback binding changed")

            runtime_receipt_hash = str(persisted_receipt["receipt_hash"])
            runtime_receipt_document_hash = canonical_hash(persisted_receipt)
            expected_output_schema_hash = canonical_hash(
                request_document["expected_output_schema"]
            )
            attested_at = str(persisted_receipt["created_at"])
            payload = {
                "runtime_receipt_id": persisted_receipt["runtime_receipt_id"],
                "runtime_request_id": request_document["runtime_request_id"],
                "workspace_id": request_document["workspace_id"],
                "project_id": request_document["project_id"],
                "template_id": request_document["template_id"],
                "profile_id": request_document["profile_id"],
                "run_id": request_document["run_id"],
                "agent_id": request_document["agent_id"],
                "team_id": request_document["team_id"],
                "role": role,
                "request_hash": request_hash,
                "runtime_receipt_hash": runtime_receipt_hash,
                "runtime_receipt_document_hash": runtime_receipt_document_hash,
                "policy_hash": request_document["policy_hash"],
                "input_ref": request_document["input_ref"],
                "provider": request_document["provider"],
                "model": request_document["model"],
                "output_schema_version": expected_output_schema_version,
                "expected_output_schema_hash": expected_output_schema_hash,
                "attested_at": attested_at,
                "verified": True,
            }
            existing = self.conn.execute(
                """SELECT * FROM template_core_research_runtime_attestations_v1
                   WHERE runtime_receipt_id=?""",
                (persisted_receipt["runtime_receipt_id"],),
            ).fetchone()
            if existing is not None:
                envelope = self._verify_runtime_attestation_row(existing, payload)
                if persisted_receipt["state"] == "completed":
                    output_attestation = self.conn.execute(
                        """SELECT *
                           FROM template_core_research_runtime_output_attestations_v1
                           WHERE runtime_receipt_id=?""",
                        (persisted_receipt["runtime_receipt_id"],),
                    ).fetchone()
                    # A completed lifecycle attestation without the second
                    # signature can only be legacy state.  Never backfill it
                    # from mutable current Artifact rows; output consumption
                    # will fail closed until a newly governed execution exists.
                    if output_attestation is not None:
                        binding = self._load_runtime_output_artifact_binding_locked(
                            request_document=request_document,
                            request_hash=request_hash,
                            receipt=persisted_receipt,
                            role=role,
                            schema_version=expected_output_schema_version,
                            schema=expected_output_schema,
                        )
                        self._verify_runtime_output_attestation_locked(
                            output_attestation, binding,
                        )
                return envelope
            envelope = self.issuer.issue_audited(
                self.conn,
                payload,
                purpose="research.runtime-receipt.v1",
                created_at=attested_at,
            )
            self.conn.execute(
                """INSERT INTO template_core_research_runtime_attestations_v1(
                       runtime_receipt_id,runtime_request_id,workspace_id,project_id,
                       template_id,profile_id,run_id,agent_id,team_id,role,
                       request_hash,runtime_receipt_hash,
                       runtime_receipt_document_hash,policy_hash,input_ref,provider,
                       model,output_schema_version,expected_output_schema_hash,
                       attestation_receipt_hash,receipt_json,attested_at
                   ) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
                (
                    persisted_receipt["runtime_receipt_id"],
                    request_document["runtime_request_id"],
                    request_document["workspace_id"],
                    request_document["project_id"],
                    request_document["template_id"],
                    request_document["profile_id"],
                    request_document["run_id"],
                    request_document["agent_id"],
                    request_document["team_id"],
                    role,
                    request_hash,
                    runtime_receipt_hash,
                    runtime_receipt_document_hash,
                    request_document["policy_hash"],
                    request_document["input_ref"],
                    request_document["provider"],
                    request_document["model"],
                    expected_output_schema_version,
                    expected_output_schema_hash,
                    envelope["receipt_hash"],
                    _json(envelope),
                    attested_at,
                ),
            )
            persisted = self.conn.execute(
                """SELECT * FROM template_core_research_runtime_attestations_v1
                   WHERE runtime_receipt_id=?""",
                (persisted_receipt["runtime_receipt_id"],),
            ).fetchone()
            if persisted is None:
                raise ValueError("runtime attestation ledger readback is missing")
            envelope = self._verify_runtime_attestation_row(persisted, payload)
            if persisted_receipt["state"] == "completed":
                binding = self._load_runtime_output_artifact_binding_locked(
                    request_document=request_document,
                    request_hash=request_hash,
                    receipt=persisted_receipt,
                    role=role,
                    schema_version=expected_output_schema_version,
                    schema=expected_output_schema,
                )
                self._issue_runtime_output_attestation_locked(binding)
            return envelope
        except ResearchError:
            raise
        except (KeyError, IndexError, TypeError, ValueError, sqlite3.Error) as exc:
            raise ResearchError(
                "research.runtime_receipt_unverified",
                "MIS Core could not verify the exact runtime request/receipt chain",
            ) from exc

    def _load_runtime_output_artifact_binding_locked(
        self,
        *,
        request_document: Mapping[str, Any],
        request_hash: str,
        receipt: Mapping[str, Any],
        role: str,
        schema_version: str,
        schema: Mapping[str, Any],
    ) -> dict[str, Any]:
        """Derive the exact completed-output bytes bound by Core's signature."""

        if receipt.get("state") != "completed":
            raise ValueError("runtime output attestation requires a completed receipt")
        output_ref = str(receipt.get("output_ref") or "")
        artifact_id = _runtime_output_artifact_id(output_ref)
        latest = self.conn.execute(
            """SELECT runtime_receipt_id FROM template_runtime_receipts_v1
               WHERE runtime_request_id=? ORDER BY revision DESC LIMIT 1""",
            (request_document["runtime_request_id"],),
        ).fetchone()
        if latest is None or latest["runtime_receipt_id"] != receipt["runtime_receipt_id"]:
            raise ValueError("only the latest completed receipt can attest output")

        dispatch = self.conn.execute(
            """SELECT *
               FROM template_core_research_runtime_dispatch_authorizations_v1
               WHERE runtime_request_id=?""",
            (request_document["runtime_request_id"],),
        ).fetchone()
        if dispatch is not None:
            dispatch_payload = self._runtime_dispatch_authorization_payload(dispatch)
            self._verify_runtime_dispatch_authorization_row(
                dispatch, dispatch_payload,
            )
            if (
                dispatch["request_hash"] != request_hash
                or dispatch["workspace_id"] != request_document["workspace_id"]
                or dispatch["project_id"] != request_document["project_id"]
                or dispatch["run_id"] != request_document["run_id"]
                or dispatch["agent_id"] != request_document["agent_id"]
                or dispatch["profile_id"] != request_document["profile_id"]
                or dispatch["team_id"] != request_document["team_id"]
                or dispatch["provider"] != request_document["provider"]
                or dispatch["model"] != request_document["model"]
                or dispatch["policy_hash"] != request_document["policy_hash"]
                or dispatch["role"] != role
                or dispatch["output_schema_version"] != schema_version
                or dispatch["output_schema_hash"] != canonical_hash(schema)
            ):
                raise ValueError("runtime dispatch output scope changed")
            # The consumed, signed dispatch snapshot is the immutable authority
            # for late provider completion.  Live Project/Run status may have
            # advanced meanwhile and must not orphan already-authorized output.
            refs = CoreRefs(
                str(dispatch["workspace_id"]), str(dispatch["project_id"]),
                str(dispatch["task_id"]), str(dispatch["plan_id"]),
                str(dispatch["run_id"]), str(dispatch["agent_id"]),
            )
        else:
            run = self.conn.execute(
                """SELECT workspace_id,task_id,agent_id,agent_plan_id,status
                   FROM runs WHERE run_id=?""",
                (request_document["run_id"],),
            ).fetchone()
            if run is None:
                raise ValueError("runtime Run authority is missing")
            plan = self.conn.execute(
                """SELECT workspace_id,task_id,run_id,agent_id,status
                   FROM agent_plans WHERE plan_id=?""",
                (run["agent_plan_id"],),
            ).fetchone()
            if (
                plan is None
                or request_document["agent_id"] != run["agent_id"]
                or run["workspace_id"] != request_document["workspace_id"]
            ):
                raise ValueError("runtime Run/Plan/Agent binding changed")
            refs = CoreRefs(
                str(request_document["workspace_id"]),
                str(request_document["project_id"]),
                str(run["task_id"]), str(run["agent_plan_id"]),
                str(request_document["run_id"]),
                str(request_document["agent_id"]),
            )
            self.assert_core_references(
                workspace_id=refs.workspace_id,
                references={
                    "project_id": refs.project_id, "task_id": refs.task_id,
                    "plan_id": refs.plan_id, "run_id": refs.run_id,
                    "actor_id": refs.actor_id,
                },
            )
        artifact = self.conn.execute(
            """SELECT artifact_id,task_id,run_id,artifact_type,content_hash,created_at
               FROM artifacts WHERE artifact_id=?""",
            (artifact_id,),
        ).fetchone()
        if (
            artifact is None
            or artifact["task_id"] != refs.task_id
            or artifact["run_id"] != refs.run_id
            or artifact["artifact_type"] != "research_artifact"
            or re.fullmatch(r"[0-9a-f]{64}", str(artifact["content_hash"] or "")) is None
        ):
            raise ValueError("Core Artifact metadata binding changed")
        artifact_created_at = _require_aware_timestamp(
            artifact["created_at"], "runtime output Artifact created_at",
        )
        receipt_created_at = _require_aware_timestamp(
            receipt["created_at"], "runtime output receipt created_at",
        )
        if datetime.fromisoformat(
            artifact_created_at.replace("Z", "+00:00")
        ) > datetime.fromisoformat(receipt_created_at.replace("Z", "+00:00")):
            raise ValueError("runtime output Artifact was created after its receipt")
        content = self._read_artifact_content_row(refs=refs, artifact_id=artifact_id)
        if (
            content is None
            or content["media_type"] != "application/json"
            or content["content_sha256"] != artifact["content_hash"]
            or content["ingested_at"] != artifact_created_at
        ):
            raise ValueError("runtime output content ledger binding changed")
        self._require_verified_artifact_metadata(
            refs=refs,
            artifact_id=artifact_id,
            expected_sha256=str(content["content_sha256"]),
            expected_media_type="application/json",
        )
        from templates.research_lab.runtime_team import (
            validate_research_runtime_output_bytes,
        )
        structured = dict(validate_research_runtime_output_bytes(
            str(content["text"]).encode("utf-8"),
            role=role,
            schema_version=schema_version,
        ))
        return {
            "runtime_receipt_id": receipt["runtime_receipt_id"],
            "runtime_request_id": request_document["runtime_request_id"],
            "request_hash": request_hash,
            "runtime_receipt_hash": receipt["receipt_hash"],
            "runtime_receipt_document_hash": canonical_hash(receipt),
            "workspace_id": refs.workspace_id,
            "project_id": refs.project_id,
            "task_id": refs.task_id,
            "plan_id": refs.plan_id,
            "run_id": refs.run_id,
            "agent_id": refs.actor_id,
            "role": role,
            "output_ref": output_ref,
            "artifact_id": artifact_id,
            "media_type": "application/json",
            "content_sha256": content["content_sha256"],
            "size_bytes": int(content["size_bytes"]),
            "artifact_created_at": artifact_created_at,
            "content_ingested_at": content["ingested_at"],
            "output_schema_version": schema_version,
            "output_schema_hash": canonical_hash(schema),
            "structured_output_hash": canonical_hash(structured),
            "attested_at": receipt["created_at"],
            "verified": True,
        }

    def _issue_runtime_output_attestation_locked(
        self, binding: Mapping[str, Any],
    ) -> Mapping[str, Any]:
        envelope = self.issuer.issue_audited(
            self.conn,
            binding,
            purpose="research.runtime-output-attestation.v1",
            created_at=str(binding["attested_at"]),
        )
        columns = tuple(binding[key] for key in (
            "runtime_receipt_id", "runtime_request_id", "request_hash",
            "runtime_receipt_hash", "runtime_receipt_document_hash",
            "workspace_id", "project_id", "task_id", "plan_id", "run_id",
            "agent_id", "role", "output_ref", "artifact_id", "media_type",
            "content_sha256", "size_bytes", "artifact_created_at",
            "content_ingested_at", "output_schema_version", "output_schema_hash",
            "structured_output_hash",
        ))
        self.conn.execute(
            """INSERT INTO template_core_research_runtime_output_attestations_v1(
                   runtime_receipt_id,runtime_request_id,request_hash,
                   runtime_receipt_hash,runtime_receipt_document_hash,
                   workspace_id,project_id,task_id,plan_id,run_id,agent_id,role,
                   output_ref,artifact_id,media_type,content_sha256,size_bytes,
                   artifact_created_at,content_ingested_at,output_schema_version,
                   output_schema_hash,structured_output_hash,
                   attestation_receipt_hash,receipt_json,attested_at
               ) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
            (*columns, envelope["receipt_hash"], _json(envelope), binding["attested_at"]),
        )
        row = self.conn.execute(
            """SELECT * FROM template_core_research_runtime_output_attestations_v1
               WHERE runtime_receipt_id=?""",
            (binding["runtime_receipt_id"],),
        ).fetchone()
        if row is None:
            raise ValueError("runtime output attestation readback is missing")
        return self._verify_runtime_output_attestation_locked(row, binding)

    def _verify_runtime_output_attestation_locked(
        self, row: sqlite3.Row, binding: Mapping[str, Any],
    ) -> Mapping[str, Any]:
        column_keys = (
            "runtime_receipt_id", "runtime_request_id", "request_hash",
            "runtime_receipt_hash", "runtime_receipt_document_hash",
            "workspace_id", "project_id", "task_id", "plan_id", "run_id",
            "agent_id", "role", "output_ref", "artifact_id", "media_type",
            "content_sha256", "size_bytes", "artifact_created_at",
            "content_ingested_at", "output_schema_version", "output_schema_hash",
            "structured_output_hash", "attested_at",
        )
        if any(row[key] != binding[key] for key in column_keys):
            raise ValueError("runtime output attestation columns changed")
        envelope = json.loads(row["receipt_json"])
        self._verify_exact_core_receipt(
            envelope,
            purpose="research.runtime-output-attestation.v1",
            bindings=binding,
            created_at=str(binding["attested_at"]),
            failure_code="research.runtime_output_attestation_unverified",
        )
        if (
            row["attestation_receipt_hash"] != envelope.get("receipt_hash")
            or row["receipt_json"] != _json(envelope)
        ):
            raise ValueError("runtime output attestation receipt changed")
        return envelope

    def _verify_runtime_attestation_row(
        self, row: sqlite3.Row, expected_payload: Mapping[str, Any],
    ) -> Mapping[str, Any]:
        if self.receipt_verifier is None:
            raise ResearchError(
                "research.runtime_receipt_unverified",
                "runtime attestation replay requires a Core receipt verifier",
            )
        try:
            envelope = json.loads(row["receipt_json"])
        except (TypeError, ValueError, json.JSONDecodeError) as exc:
            raise ResearchError(
                "research.runtime_receipt_unverified",
                "runtime attestation ledger receipt is invalid",
            ) from exc
        column_bindings = {
            "runtime_receipt_id": row["runtime_receipt_id"],
            "runtime_request_id": row["runtime_request_id"],
            "workspace_id": row["workspace_id"],
            "project_id": row["project_id"],
            "template_id": row["template_id"],
            "profile_id": row["profile_id"],
            "run_id": row["run_id"],
            "agent_id": row["agent_id"],
            "team_id": row["team_id"],
            "role": row["role"],
            "request_hash": row["request_hash"],
            "runtime_receipt_hash": row["runtime_receipt_hash"],
            "runtime_receipt_document_hash": row["runtime_receipt_document_hash"],
            "policy_hash": row["policy_hash"],
            "input_ref": row["input_ref"],
            "provider": row["provider"],
            "model": row["model"],
            "output_schema_version": row["output_schema_version"],
            "expected_output_schema_hash": row["expected_output_schema_hash"],
            "attested_at": row["attested_at"],
            "verified": True,
        }
        payload = envelope.get("payload") if isinstance(envelope, Mapping) else None
        proof = envelope.get("proof") if isinstance(envelope, Mapping) else None
        expected_payload_keys = set(column_bindings) | {
            "authority",
            "audit_id",
            "issuer_key_id",
            "issuer_key_fingerprint",
        }
        expected_proof_keys = {
            "algorithm",
            "key_id",
            "key_fingerprint_sha256",
            "purpose",
            "payload_sha256",
            "value",
        }
        if (
            column_bindings != dict(expected_payload)
            or not isinstance(payload, Mapping)
            or not isinstance(proof, Mapping)
            or set(envelope) != {"payload", "proof", "receipt_hash"}
            or set(payload) != expected_payload_keys
            or set(proof) != expected_proof_keys
            or any(payload.get(key) != value for key, value in column_bindings.items())
            or payload.get("authority") != "mis_core"
            or not isinstance(payload.get("audit_id"), str)
            or not payload.get("audit_id")
            or not isinstance(payload.get("issuer_key_id"), str)
            or not payload.get("issuer_key_id")
            or re.fullmatch(
                r"[0-9a-f]{64}", str(payload.get("issuer_key_fingerprint") or "")
            ) is None
            or proof.get("algorithm") != "ed25519"
            or proof.get("purpose") != "research.runtime-receipt.v1"
            or proof.get("key_id") != payload.get("issuer_key_id")
            or proof.get("key_fingerprint_sha256")
            != payload.get("issuer_key_fingerprint")
            or proof.get("payload_sha256") != canonical_hash(payload)
            or not isinstance(proof.get("value"), str)
            or not proof.get("value")
            or envelope.get("receipt_hash")
            != canonical_hash({"payload": dict(payload), "proof": dict(proof)})
            or row["attestation_receipt_hash"] != envelope.get("receipt_hash")
            or _json(envelope) != row["receipt_json"]
        ):
            raise ResearchError(
                "research.runtime_receipt_unverified",
                "runtime attestation ledger binding changed",
            )
        require_core_receipt(
            envelope,
            trust=self.receipt_verifier,
            purpose="research.runtime-receipt.v1",
            bindings=column_bindings,
        )
        proof = dict(proof)
        audit_id = str(payload.get("audit_id") or "")
        audit = self.conn.execute(
            """SELECT purpose,payload_hash,key_id,created_at
               FROM template_core_receipt_audit_v1 WHERE audit_id=?""",
            (audit_id,),
        ).fetchone()
        if audit is None or tuple(audit) != (
            "research.runtime-receipt.v1",
            canonical_hash(payload),
            proof.get("key_id"),
            row["attested_at"],
        ):
            raise ResearchError(
                "research.runtime_receipt_unverified",
                "runtime attestation Audit binding changed",
            )
        try:
            _verify_canonical_audit_anchor(
                payload,
                purpose="research.runtime-receipt.v1",
                key_id=str(proof.get("key_id") or ""),
                key_fingerprint=str(proof.get("key_fingerprint_sha256") or ""),
                core_connection=self.conn,
            )
        except ValueError as exc:
            raise ResearchError(
                "research.runtime_receipt_unverified",
                "runtime attestation Audit chain changed",
            ) from exc
        return envelope

    def read_runtime_resume_authority(
        self,
        *,
        runtime_request_id: str,
        checkpoint_ref: str,
        action_hash: str,
    ) -> Mapping[str, Any]:
        """Read one exact current Approval/PreparedAction resume authority.

        This is deliberately read-only.  ``OpenJiuwenRuntimeService.resume``
        independently revalidates and consumes the same rows under
        ``BEGIN IMMEDIATE`` before any provider call, closing the read/use race.
        """

        try:
            _require_lower_sha256(action_hash, "runtime resume action hash")
            with _transaction_scope(
                self.conn, "research_runtime_resume_authority", immediate=False,
            ):
                request = self.conn.execute(
                    """SELECT * FROM template_runtime_requests_v1
                       WHERE runtime_request_id=?""",
                    (runtime_request_id,),
                ).fetchone()
                if request is None:
                    raise ValueError("runtime request is missing")
                request_document = _runtime_request_document_from_row(request)
                request_hash = _runtime_request_hash_from_row(request)
                if (
                    request["request_hash"] != request_hash
                    or request_document["template_id"] != "research_lab"
                    or request["checkpoint_ref"] != checkpoint_ref
                    or request["pending_action_hash"] != action_hash
                ):
                    raise ValueError("runtime resume request authority changed")
                run = self.conn.execute(
                    """SELECT workspace_id,task_id,agent_id,agent_plan_id
                       FROM runs WHERE run_id=?""",
                    (request_document["run_id"],),
                ).fetchone()
                if (
                    run is None
                    or run["workspace_id"] != request_document["workspace_id"]
                    or run["agent_id"] != request_document["agent_id"]
                ):
                    raise ValueError("runtime resume Run authority changed")
                refs = CoreRefs(
                    request_document["workspace_id"], request_document["project_id"],
                    str(run["task_id"]), str(run["agent_plan_id"]),
                    request_document["run_id"], request_document["agent_id"],
                )
                self._assert_core_references_with_run_statuses(
                    workspace_id=refs.workspace_id,
                    references={
                        "project_id": refs.project_id, "task_id": refs.task_id,
                        "plan_id": refs.plan_id, "run_id": refs.run_id,
                        "actor_id": refs.actor_id,
                    },
                    allowed_run_statuses={"running"},
                )
                actions = self.conn.execute(
                    """SELECT * FROM prepared_actions
                       WHERE target_resource=?
                         AND action_type='template_runtime.resume'
                         AND action_hash=?""",
                    (runtime_request_id, action_hash),
                ).fetchall()
                if len(actions) != 1:
                    raise ValueError("runtime resume PreparedAction is not unique")
                action = dict(actions[0])
                approval_id = str(action.get("approval_id") or "")
                approval = self.conn.execute(
                    "SELECT * FROM approvals WHERE approval_id=?",
                    (approval_id,),
                ).fetchone()
                if approval is None:
                    raise ValueError("runtime resume Approval is missing")
                approval = dict(approval)
                expected_action = {
                    "workspace_id": refs.workspace_id,
                    "task_id": refs.task_id,
                    "run_id": refs.run_id,
                    "requested_by_agent_id": refs.actor_id,
                    "action_type": "template_runtime.resume",
                    "target_resource": runtime_request_id,
                    "action_hash": action_hash,
                }
                expected_approval = {
                    "task_id": refs.task_id,
                    "run_id": refs.run_id,
                    "requested_by_agent_id": refs.actor_id,
                    "decision": "approved",
                    "subject_type": "template_runtime",
                    "subject_id": runtime_request_id,
                    "subject_hash": action_hash,
                }
                if any(action.get(key) != value for key, value in expected_action.items()):
                    raise ValueError("runtime resume PreparedAction scope changed")
                if any(approval.get(key) != value for key, value in expected_approval.items()):
                    raise ValueError("runtime resume Approval scope changed")
                for value in (action.get("expires_at"), approval.get("expires_at")):
                    if value:
                        expires = _require_aware_timestamp(value, "runtime resume expiry")
                        if datetime.fromisoformat(
                            expires.replace("Z", "+00:00")
                        ) <= datetime.now(timezone.utc):
                            raise ValueError("runtime resume authority expired")
                intent = self.conn.execute(
                    """SELECT * FROM template_runtime_resume_intents_v1
                       WHERE runtime_request_id=?""",
                    (runtime_request_id,),
                ).fetchone()
                first_use = (
                    request["state"] == "waiting_approval"
                    and request["action_hash_consumed_at"] is None
                    and action.get("status") == "approved"
                    and intent is None
                )
                replay = (
                    request["action_hash_consumed_at"] is not None
                    and action.get("status") == "consumed"
                    and action.get("provider_side_effect_id")
                    == f"runtime:{runtime_request_id}"
                    and intent is not None
                    and intent["intent_contract_version"]
                    == "runtime-resume-intent/v2"
                    and intent["request_hash"] == request_hash
                    and intent["checkpoint_ref"] == checkpoint_ref
                    and intent["action_hash"] == action_hash
                    and intent["approval_id"] == approval_id
                    and intent["prepared_action_id"] == action.get("action_id")
                )
                if not first_use and not replay:
                    raise ValueError("runtime resume authority state is not current")
                return {
                    "decision": "allow",
                    "approval_id": approval_id,
                    "prepared_action": action,
                }
        except ResearchError:
            raise
        except Exception as exc:
            raise ResearchError(
                "research.runtime_resume_denied",
                "MIS Core denied the current runtime resume authority",
            ) from exc

    def read_runtime_resume_recovery(
        self,
        *,
        runtime_request_id: str,
        checkpoint_ref: str,
        action_hash: str,
        refs: CoreRefs,
    ) -> Mapping[str, Any]:
        """Choose immutable replay/reconcile or current first-use authority."""

        try:
            _require_lower_sha256(action_hash, "runtime resume action hash")
            request = self.conn.execute(
                "SELECT * FROM template_runtime_requests_v1 WHERE runtime_request_id=?",
                (runtime_request_id,),
            ).fetchone()
            if request is None:
                raise ValueError("runtime resume request is missing")
            document = _runtime_request_document_from_row(request)
            request_hash = _runtime_request_hash_from_row(request)
            if (
                request["request_hash"] != request_hash
                or document["template_id"] != "research_lab"
                or document["workspace_id"] != refs.workspace_id
                or document["project_id"] != refs.project_id
                or document["run_id"] != refs.run_id
                or document["agent_id"] != refs.actor_id
                or request["checkpoint_ref"] != checkpoint_ref
                or request["pending_action_hash"] != action_hash
            ):
                raise ValueError("runtime resume request scope changed")
            snapshot = self.conn.execute(
                """SELECT *
                   FROM template_core_research_runtime_resume_authorizations_v1
                   WHERE runtime_request_id=?""",
                (runtime_request_id,),
            ).fetchone()
            intent = self.conn.execute(
                """SELECT * FROM template_runtime_resume_intents_v1
                   WHERE runtime_request_id=?""",
                (runtime_request_id,),
            ).fetchone()
            latest_receipt = self.conn.execute(
                """SELECT * FROM template_runtime_receipts_v1
                   WHERE runtime_request_id=? ORDER BY revision DESC LIMIT 1""",
                (runtime_request_id,),
            ).fetchone()
            latest_attestation = (
                self.conn.execute(
                    """SELECT *
                       FROM template_core_research_runtime_resume_attestations_v1
                       WHERE runtime_receipt_id=?""",
                    (latest_receipt["runtime_receipt_id"],),
                ).fetchone()
                if latest_receipt is not None else None
            )
            if snapshot is not None:
                payload = {
                    key: snapshot[key]
                    for key in (
                        "runtime_request_id", "request_hash", "checkpoint_ref",
                        "action_hash", "resume_intent_token", "approval_id",
                        "prepared_action_id", "workspace_id", "project_id",
                        "task_id", "plan_id", "run_id", "agent_id",
                        "approval_expires_at", "prepared_action_expires_at",
                        "consumed_at",
                    )
                } | {"authorized": True}
                self._verify_runtime_resume_authorization_row(snapshot, payload)
                if (
                    snapshot["request_hash"] != request_hash
                    or snapshot["checkpoint_ref"] != checkpoint_ref
                    or snapshot["action_hash"] != action_hash
                    or snapshot["workspace_id"] != refs.workspace_id
                    or snapshot["project_id"] != refs.project_id
                    or snapshot["task_id"] != refs.task_id
                    or snapshot["plan_id"] != refs.plan_id
                    or snapshot["run_id"] != refs.run_id
                    or snapshot["agent_id"] != refs.actor_id
                    or intent is None
                    or intent["intent_contract_version"]
                    != "runtime-resume-intent/v2"
                    or intent["resume_intent_token"]
                    != snapshot["resume_intent_token"]
                    or intent["request_hash"] != request_hash
                    or intent["checkpoint_ref"] != checkpoint_ref
                    or intent["action_hash"] != action_hash
                    or intent["approval_id"] != snapshot["approval_id"]
                    or intent["prepared_action_id"]
                    != snapshot["prepared_action_id"]
                ):
                    raise ValueError("runtime resume recovery binding changed")
                return {
                    "mode": (
                        "attested"
                        if latest_attestation is not None
                        and request["state"] in {
                            "completed", "failed", "cancelled",
                        }
                        else "reconcile"
                    ),
                    "approval_id": snapshot["approval_id"],
                    "prepared_action_id": snapshot["prepared_action_id"],
                    "authorization_receipt_hash": snapshot[
                        "authorization_receipt_hash"
                    ],
                }
            if (
                latest_attestation is not None
                and request["state"] in {"completed", "failed", "cancelled"}
                and latest_receipt is not None
            ):
                supplied = _runtime_receipt_document_from_row(latest_receipt)
                self.verify_runtime_resume_receipt_readback(
                    runtime_request_id=runtime_request_id,
                    checkpoint_ref=checkpoint_ref,
                    action_hash=action_hash,
                    receipt=supplied,
                    approval_id=str(latest_attestation["approval_id"]),
                    prepared_action_id=str(
                        latest_attestation["prepared_action_id"]
                    ),
                )
                return {
                    "mode": "attested",
                    "approval_id": latest_attestation["approval_id"],
                    "prepared_action_id": latest_attestation[
                        "prepared_action_id"
                    ],
                    "authorization_receipt_hash": latest_attestation[
                        "attestation_receipt_hash"
                    ],
                    "legacy_terminal_attestation": True,
                }
            if intent is not None or request["action_hash_consumed_at"] is not None:
                raise ValueError("consumed runtime resume lost immutable authority")
            authority = dict(self.read_runtime_resume_authority(
                runtime_request_id=runtime_request_id,
                checkpoint_ref=checkpoint_ref,
                action_hash=action_hash,
            ))
            action = authority["prepared_action"]
            if (
                action.get("workspace_id") != refs.workspace_id
                or action.get("task_id") != refs.task_id
                or action.get("run_id") != refs.run_id
                or action.get("requested_by_agent_id") != refs.actor_id
            ):
                raise ValueError("runtime resume live authority scope changed")
            run = self.conn.execute(
                "SELECT agent_plan_id FROM runs WHERE run_id=?", (refs.run_id,),
            ).fetchone()
            if run is None or run["agent_plan_id"] != refs.plan_id:
                raise ValueError("runtime resume live plan scope changed")
            return {"mode": "first_use", **authority}
        except ResearchError:
            raise
        except Exception as exc:
            raise ResearchError(
                "research.runtime_resume_denied",
                "MIS Core denied runtime resume recovery scope",
            ) from exc

    def assert_runtime_resume_recovery_references(
        self, *, runtime_request_id: str, refs: CoreRefs,
    ) -> None:
        """Bind authenticated refs to a signed consumed snapshot, without live policy."""

        snapshot = self.conn.execute(
            """SELECT *
               FROM template_core_research_runtime_resume_authorizations_v1
               WHERE runtime_request_id=?""",
            (runtime_request_id,),
        ).fetchone()
        if snapshot is None:
            raise ValueError("runtime resume recovery snapshot is missing")
        payload = {
            key: snapshot[key]
            for key in (
                "runtime_request_id", "request_hash", "checkpoint_ref",
                "action_hash", "resume_intent_token", "approval_id",
                "prepared_action_id", "workspace_id", "project_id",
                "task_id", "plan_id", "run_id", "agent_id",
                "approval_expires_at", "prepared_action_expires_at",
                "consumed_at",
            )
        } | {"authorized": True}
        self._verify_runtime_resume_authorization_row(snapshot, payload)
        if tuple(
            snapshot[field]
            for field in (
                "workspace_id", "project_id", "task_id", "plan_id", "run_id",
                "agent_id",
            )
        ) != (
            refs.workspace_id, refs.project_id, refs.task_id, refs.plan_id,
            refs.run_id, refs.actor_id,
        ):
            raise ValueError("runtime resume recovery scope does not match authentication")

    def assert_runtime_dispatch_recovery_references(
        self, *, runtime_request_id: str, refs: CoreRefs,
    ) -> None:
        """Bind authenticated refs to an immutable consumed dispatch snapshot."""

        snapshot = self.conn.execute(
            """SELECT *
               FROM template_core_research_runtime_dispatch_authorizations_v1
               WHERE runtime_request_id=?""",
            (runtime_request_id,),
        ).fetchone()
        if snapshot is None:
            raise ValueError("runtime dispatch recovery snapshot is missing")
        payload = self._runtime_dispatch_authorization_payload(snapshot)
        self._verify_runtime_dispatch_authorization_row(snapshot, payload)
        if tuple(
            snapshot[field]
            for field in (
                "workspace_id", "project_id", "task_id", "plan_id", "run_id",
                "actor_id",
            )
        ) != (
            refs.workspace_id, refs.project_id, refs.task_id, refs.plan_id,
            refs.run_id, refs.actor_id,
        ):
            raise ValueError(
                "runtime dispatch recovery scope does not match authentication"
            )

    def read_runtime_dispatch_recovery(
        self,
        *,
        runtime_request_id: str,
        input_event_id: str,
        input_ref: str,
        operation_request_hash: str,
        operation_idempotency_key: str,
        refs: CoreRefs,
    ) -> Mapping[str, Any]:
        """Return current first-use authority or immutable start recovery."""

        _require_lower_sha256(
            operation_request_hash, "runtime dispatch operation request hash",
        )
        snapshot = self.conn.execute(
            """SELECT *
               FROM template_core_research_runtime_dispatch_authorizations_v1
               WHERE runtime_request_id=?""",
            (runtime_request_id,),
        ).fetchone()
        if snapshot is None:
            return self._read_runtime_dispatch_first_use(
                runtime_request_id=runtime_request_id,
                input_event_id=input_event_id,
                input_ref=input_ref,
                operation_request_hash=operation_request_hash,
                operation_idempotency_key=operation_idempotency_key,
                refs=refs,
            )
        payload = self._runtime_dispatch_authorization_payload(snapshot)
        self._verify_runtime_dispatch_authorization_row(snapshot, payload)
        if (
            snapshot["input_event_id"] != input_event_id
            or snapshot["input_ref"] != input_ref
            or tuple(
                snapshot[field]
                for field in (
                    "workspace_id", "project_id", "task_id", "plan_id",
                    "run_id", "actor_id",
                )
            ) != (
                refs.workspace_id, refs.project_id, refs.task_id, refs.plan_id,
                refs.run_id, refs.actor_id,
            )
        ):
            raise ResearchError(
                "research.runtime_dispatch_denied",
                "runtime dispatch recovery scope changed",
            )
        if operation_idempotency_key != snapshot["operation_idempotency_key"]:
            if not re.fullmatch(
                r"runtime-dispatch-reconcile:[0-9a-f]{48}",
                operation_idempotency_key,
            ):
                raise ResearchError(
                    "research.runtime_dispatch_denied",
                    "runtime dispatch reconcile key has an invalid format",
                )
            previous = self.conn.execute(
                """SELECT * FROM template_research_operations_v1
                   WHERE workspace_id=? AND operation='runtime/dispatch'
                     AND status='committed' AND result_json IS NOT NULL
                   ORDER BY committed_at DESC""",
                (refs.workspace_id,),
            ).fetchall()
            authorized_next = False
            for row in previous:
                try:
                    result = json.loads(row["result_json"])
                except (TypeError, ValueError, json.JSONDecodeError):
                    continue
                if (
                    isinstance(result, Mapping)
                    and result.get("runtime_request_id") == runtime_request_id
                    and result.get("reconcile_required") is True
                    and result.get("next_reconcile_idempotency_key")
                    == operation_idempotency_key
                ):
                    authorized_next = self._verify_runtime_dispatch_continuation(
                        row=row, result=result, refs=refs,
                    )
                    break
            if not authorized_next:
                raise ResearchError(
                    "research.runtime_dispatch_denied",
                    "runtime dispatch reconcile key is not a committed continuation",
                )
        request = self.conn.execute(
            "SELECT * FROM template_runtime_requests_v1 WHERE runtime_request_id=?",
            (runtime_request_id,),
        ).fetchone()
        intent = self.conn.execute(
            """SELECT * FROM template_runtime_start_intents_v1
               WHERE runtime_request_id=?""",
            (runtime_request_id,),
        ).fetchone()
        if (
            request is None
            or _runtime_request_hash_from_row(request) != request["request_hash"]
            or request["request_hash"] != snapshot["request_hash"]
            or intent is None
            or intent["start_intent_token"] != snapshot["start_intent_token"]
            or intent["request_hash"] != snapshot["request_hash"]
        ):
            raise ResearchError(
                "research.runtime_dispatch_denied",
                "runtime dispatch immutable start binding changed",
            )
        # Terminal runtime state is already a durable local readback.  Return
        # it without another provider call; coordinator verification below
        # creates or re-verifies the Core attestation before any terminal claim.
        attested = request["state"] in {"completed", "failed", "cancelled"}
        return {
            "mode": "attested" if attested else "reconcile",
            "runtime_request": RuntimeRequest(**_runtime_request_document_from_row(request)),
            "role": snapshot["role"],
            "authorization_receipt_hash": snapshot[
                "authorization_receipt_hash"
            ],
        }

    def _verify_runtime_dispatch_continuation(
        self, *, row: sqlite3.Row, result: Mapping[str, Any], refs: CoreRefs,
    ) -> bool:
        """Accept only a fully signed, audited, exact-scope continuation."""

        failure_code = "research.runtime_dispatch_denied"
        try:
            request = json.loads(row["request_json"])
            receipt = json.loads(row["receipt_json"])
        except (TypeError, ValueError, json.JSONDecodeError) as exc:
            raise ResearchError(
                failure_code,
                "runtime dispatch continuation is not canonical signed state",
            ) from exc
        expected_scope = {
            "operation": "runtime/dispatch",
            "workspace_id": refs.workspace_id,
            "project_id": refs.project_id,
            "task_id": refs.task_id,
            "plan_id": refs.plan_id,
            "run_id": refs.run_id,
            "actor_id": refs.actor_id,
        }
        body = request.get("body") if isinstance(request, Mapping) else None
        if (
            not isinstance(body, Mapping)
            or set(request) != set(expected_scope) | {"body"}
            or any(request.get(key) != value for key, value in expected_scope.items())
            or set(body) != {
                "idempotency_key", "requested_at", "runtime_request_id",
                "input_event_id", "input_ref",
            }
            or body.get("idempotency_key") != row["idempotency_key"]
            or body.get("runtime_request_id") != result.get("runtime_request_id")
            or row["workspace_id"] != refs.workspace_id
            or row["project_id"] != refs.project_id
            or row["run_id"] != refs.run_id
            or row["operation"] != "runtime/dispatch"
            or row["status"] != "committed"
            or _json(request) != row["request_json"]
            or canonical_hash(request) != row["request_hash"]
            or _json(result) != row["result_json"]
            or result.get("operation") != "runtime/dispatch"
            or result.get("request_hash") != row["request_hash"]
            or result.get("run_id") != refs.run_id
            or result.get("committed") is not True
            or result.get("committed_at") != row["committed_at"]
        ):
            raise ResearchError(
                failure_code,
                "runtime dispatch continuation scope or result binding changed",
            )
        self._verify_exact_core_receipt(
            receipt,
            purpose="research.operation-execute.v1",
            bindings=result,
            created_at=str(row["committed_at"]),
            failure_code=failure_code,
        )
        if _json(receipt) != row["receipt_json"]:
            raise ResearchError(
                failure_code, "runtime dispatch continuation receipt changed",
            )
        return True

    def _read_runtime_dispatch_first_use(
        self,
        *,
        runtime_request_id: str,
        input_event_id: str,
        input_ref: str,
        operation_request_hash: str,
        operation_idempotency_key: str,
        refs: CoreRefs,
    ) -> Mapping[str, Any]:
        self._assert_core_references_with_run_statuses(
            workspace_id=refs.workspace_id,
            references={
                "project_id": refs.project_id, "task_id": refs.task_id,
                "plan_id": refs.plan_id, "run_id": refs.run_id,
                "actor_id": refs.actor_id,
            },
            allowed_run_statuses={"running"},
        )
        values = self._resolve_runtime_dispatch_authority(
            runtime_request_id=runtime_request_id,
            input_event_id=input_event_id,
            input_ref=input_ref,
            operation_request_hash=operation_request_hash,
            operation_idempotency_key=operation_idempotency_key,
            refs=refs,
        )
        if self.conn.execute(
            """SELECT 1 FROM template_runtime_requests_v1
               WHERE runtime_request_id=?""",
            (runtime_request_id,),
        ).fetchone() is not None:
            raise ResearchError(
                "research.runtime_dispatch_denied",
                "runtime dispatch request exists without immutable authority",
            )
        return {
            "mode": "first_use",
            "runtime_request": values["runtime_request"],
            "role": values["role"],
            "approval_id": values["approval"]["approval_id"],
            "prepared_action": values["prepared_action"],
            "dispatch_authority": {
                key: values[key]
                for key in (
                    "operation_request_hash", "operation_idempotency_key",
                    "input_event_id", "input_ref", "action_hash",
                    "approval_id", "prepared_action_id", "task_id",
                    "plan_id", "actor_id",
                )
            },
        }

    def _resolve_runtime_dispatch_authority(
        self,
        *,
        runtime_request_id: str,
        input_event_id: str,
        input_ref: str,
        operation_request_hash: str,
        operation_idempotency_key: str,
        refs: CoreRefs,
    ) -> Mapping[str, Any]:
        event_row = self.conn.execute(
            """SELECT * FROM template_domain_outbox_v1
               WHERE event_id=? AND workspace_id=? AND project_id=?
                 AND namespace='research_lab'""",
            (input_event_id, refs.workspace_id, refs.project_id),
        ).fetchone()
        if event_row is None:
            raise ResearchError(
                "research.runtime_dispatch_denied",
                "runtime dispatch input event is unavailable",
            )
        try:
            event = json.loads(event_row["event_json"])
        except (TypeError, json.JSONDecodeError) as exc:
            raise ResearchError(
                "research.runtime_dispatch_denied",
                "runtime dispatch input event is invalid",
            ) from exc
        if (
            canonical_hash(event) != event_row["event_hash"]
            or event.get("event_id") != input_event_id
            or event.get("workspace_id") != refs.workspace_id
            or event.get("project_id") != refs.project_id
            or event.get("task_id") != refs.task_id
            or event.get("run_id") != refs.run_id
            or event.get("template_id") != "research_lab"
            or input_ref not in list(event.get("evidence_refs") or ())
        ):
            raise ResearchError(
                "research.runtime_dispatch_denied",
                "runtime dispatch event scope or evidence changed",
            )
        from templates.research_lab.runtime_team import (
            DEFAULT_TEAM,
            RESEARCH_OUTPUT_SCHEMAS,
        )
        steps = [step for step in DEFAULT_TEAM if step.input_event == event.get("event_type")]
        if len(steps) != 1:
            raise ResearchError(
                "research.runtime_dispatch_denied",
                "runtime dispatch event does not select one frozen team step",
            )
        step = steps[0]
        schema = RESEARCH_OUTPUT_SCHEMAS[step.output_schema]
        artifact_id = _runtime_output_artifact_id(input_ref)
        content = self._read_artifact_content_row(refs=refs, artifact_id=artifact_id)
        if content is None:
            raise ResearchError(
                "research.runtime_dispatch_denied",
                "runtime dispatch input Artifact content is unavailable",
            )
        self._require_verified_artifact_metadata(
            refs=refs,
            artifact_id=artifact_id,
            expected_sha256=str(content["content_sha256"]),
            expected_media_type=str(content["media_type"]),
        )
        run = self.conn.execute(
            """SELECT agent_id,agent_plan_id FROM runs WHERE run_id=?""",
            (refs.run_id,),
        ).fetchone()
        if run is None or run["agent_plan_id"] != refs.plan_id:
            raise ResearchError(
                "research.runtime_dispatch_denied", "runtime dispatch Run changed",
            )
        agent_id = str(run["agent_id"])
        profile_id = str(event.get("profile_id") or "research_lab_full")
        team_id = "research_lab.production"
        provider = "openjiuwen"
        model = "research-default"
        policy_hash = canonical_hash({
            "contract_version": "research-runtime-dispatch-policy/v1",
            "profile_id": profile_id, "team_id": team_id,
            "role": step.role, "input_event": step.input_event,
            "tool_policy": step.tool_policy,
            "approval_policy": step.approval_policy,
            "provider": provider, "model": model,
            "output_schema_version": step.output_schema,
            "output_schema_hash": canonical_hash(schema),
        })
        runtime_idempotency_key = (
            "research-runtime:" + canonical_hash({
                "runtime_request_id": runtime_request_id,
                "workspace_id": refs.workspace_id,
                "run_id": refs.run_id,
                "input_event_id": input_event_id,
            })[:48]
        )
        runtime_request = RuntimeRequest(
            runtime_request_id=runtime_request_id,
            workspace_id=refs.workspace_id,
            project_id=refs.project_id,
            template_id="research_lab",
            profile_id=profile_id,
            run_id=refs.run_id,
            agent_id=agent_id,
            team_id=team_id,
            provider=provider,
            model=model,
            policy_hash=policy_hash,
            idempotency_key=runtime_idempotency_key,
            checkpoint_ref=None,
            input_ref=input_ref,
            expected_output_schema=schema,
            expected_output_schema_version=step.output_schema,
        )
        request_hash = canonical_hash(_runtime_request_document(runtime_request))
        action_hash = canonical_hash({
            "operation": "template_runtime.dispatch",
            "runtime_request_id": runtime_request_id,
            "request_hash": request_hash,
            "input_event_id": input_event_id,
            "input_event_hash": event_row["event_hash"],
            "input_ref": input_ref,
            "input_artifact_sha256": content["content_sha256"],
        })
        actions = self.conn.execute(
            """SELECT * FROM prepared_actions
               WHERE action_type='template_runtime.dispatch'
                 AND target_resource=? AND action_hash=? AND status='approved'""",
            (runtime_request_id, action_hash),
        ).fetchall()
        if len(actions) != 1:
            raise ResearchError(
                "research.runtime_dispatch_denied",
                "runtime dispatch PreparedAction is missing or ambiguous",
            )
        prepared_action = dict(actions[0])
        approval = self.conn.execute(
            "SELECT * FROM approvals WHERE approval_id=?",
            (prepared_action["approval_id"],),
        ).fetchone()
        if approval is None:
            raise ResearchError(
                "research.runtime_dispatch_denied",
                "runtime dispatch Approval is missing",
            )
        approval = dict(approval)
        expected_action = {
            "workspace_id": refs.workspace_id, "task_id": refs.task_id,
            "run_id": refs.run_id, "requested_by_agent_id": agent_id,
            "action_type": "template_runtime.dispatch",
            "target_resource": runtime_request_id, "action_hash": action_hash,
            "status": "approved",
        }
        expected_approval = {
            "task_id": refs.task_id, "run_id": refs.run_id,
            "requested_by_agent_id": agent_id, "decision": "approved",
            "subject_type": "template_runtime",
            "subject_id": runtime_request_id, "subject_hash": action_hash,
        }
        if any(prepared_action.get(k) != v for k, v in expected_action.items()):
            raise ResearchError(
                "research.runtime_dispatch_denied",
                "runtime dispatch PreparedAction scope changed",
            )
        if any(approval.get(k) != v for k, v in expected_approval.items()):
            raise ResearchError(
                "research.runtime_dispatch_denied",
                "runtime dispatch Approval scope changed",
            )
        return {
            "runtime_request": runtime_request,
            "operation_request_hash": operation_request_hash,
            "operation_idempotency_key": operation_idempotency_key,
            "input_event_id": input_event_id,
            "input_event_hash": event_row["event_hash"],
            "input_event_type": event["event_type"],
            "input_ref": input_ref,
            "input_artifact_id": artifact_id,
            "input_artifact_sha256": content["content_sha256"],
            "role": step.role,
            "action_hash": action_hash,
            "approval_id": approval["approval_id"],
            "prepared_action_id": prepared_action["action_id"],
            "approval": approval,
            "prepared_action": prepared_action,
            "actor_id": refs.actor_id,
            "task_id": refs.task_id,
            "plan_id": refs.plan_id,
            "refs": refs,
        }

    def validate_runtime_dispatch_authority_locked(
        self,
        *,
        request: Mapping[str, Any],
        start_intent_token: str,
        authority: Mapping[str, Any],
        consumed_at: str,
    ) -> None:
        """Consume one exact dispatch action and sign its immutable snapshot."""

        request_document = _runtime_request_document_from_row(request)
        refs = CoreRefs(
            str(request_document["workspace_id"]),
            str(request_document["project_id"]),
            str(authority["task_id"]),
            str(authority["plan_id"]),
            str(request_document["run_id"]),
            str(authority["actor_id"]),
        )
        resolved = self._resolve_runtime_dispatch_authority(
            runtime_request_id=str(request_document["runtime_request_id"]),
            input_event_id=str(authority["input_event_id"]),
            input_ref=str(request_document["input_ref"]),
            operation_request_hash=str(authority["operation_request_hash"]),
            operation_idempotency_key=str(authority["operation_idempotency_key"]),
            refs=refs,
        )
        expected_request = resolved["runtime_request"]
        request_hash = canonical_hash(_runtime_request_document(expected_request))
        if (
            request_document != _runtime_request_document(expected_request)
            or request["request_hash"] != request_hash
            or start_intent_token != canonical_hash({
                "operation": "start",
                "runtime_request_id": request_document["runtime_request_id"],
                "request_hash": request_hash,
            })
            or authority.get("input_ref") != request_document["input_ref"]
            or authority.get("action_hash") != resolved["action_hash"]
            or authority.get("approval_id") != resolved["approval_id"]
            or authority.get("prepared_action_id")
            != resolved["prepared_action_id"]
        ):
            raise ValueError("runtime dispatch authority changed before consumption")
        approval = resolved["approval"]
        action = resolved["prepared_action"]
        consumed_time = datetime.fromisoformat(
            _require_aware_timestamp(
                consumed_at, "runtime dispatch consumed_at",
            ).replace("Z", "+00:00")
        )
        for value in (approval.get("expires_at"), action.get("expires_at")):
            if value is not None and datetime.fromisoformat(
                _require_aware_timestamp(
                    value, "runtime dispatch expiry",
                ).replace("Z", "+00:00")
            ) <= consumed_time:
                raise ValueError("runtime dispatch authority expired before consumption")
        permission_receipt = self.authorize_research_action(
            action="research_lab.permission.compute.remote", refs=refs,
        )
        permission_payload = permission_receipt.get("payload")
        if (
            not isinstance(permission_payload, Mapping)
            or permission_payload.get("decision") != "allow"
            or permission_payload.get("action")
            != "research_lab.permission.compute.remote"
            or permission_payload.get("workspace_id") != refs.workspace_id
            or permission_payload.get("project_id") != refs.project_id
            or permission_payload.get("task_id") != refs.task_id
            or permission_payload.get("plan_id") != refs.plan_id
            or permission_payload.get("run_id") != refs.run_id
            or permission_payload.get("actor_id") != refs.actor_id
            or re.fullmatch(
                r"[0-9a-f]{64}",
                str(permission_receipt.get("receipt_hash") or ""),
            ) is None
        ):
            raise ValueError("runtime dispatch permission receipt changed")
        payload = {
            "runtime_request_id": request_document["runtime_request_id"],
            "request_hash": request_hash,
            "start_intent_token": start_intent_token,
            "operation_request_hash": resolved["operation_request_hash"],
            "operation_idempotency_key": resolved["operation_idempotency_key"],
            "workspace_id": refs.workspace_id,
            "project_id": refs.project_id,
            "task_id": refs.task_id,
            "plan_id": refs.plan_id,
            "run_id": refs.run_id,
            "actor_id": refs.actor_id,
            "agent_id": request_document["agent_id"],
            "input_event_id": resolved["input_event_id"],
            "input_event_hash": resolved["input_event_hash"],
            "input_event_type": resolved["input_event_type"],
            "input_ref": resolved["input_ref"],
            "input_artifact_id": resolved["input_artifact_id"],
            "input_artifact_sha256": resolved["input_artifact_sha256"],
            "role": resolved["role"],
            "profile_id": request_document["profile_id"],
            "team_id": request_document["team_id"],
            "provider": request_document["provider"],
            "model": request_document["model"],
            "policy_hash": request_document["policy_hash"],
            "output_schema_version": request_document[
                "expected_output_schema_version"
            ],
            "output_schema_hash": canonical_hash(
                request_document["expected_output_schema"]
            ),
            "approval_id": resolved["approval_id"],
            "prepared_action_id": resolved["prepared_action_id"],
            "action_hash": resolved["action_hash"],
            "permission_receipt_hash": permission_receipt["receipt_hash"],
            "approval_expires_at": approval.get("expires_at"),
            "prepared_action_expires_at": action.get("expires_at"),
            "consumed_at": consumed_at,
            "authorized": True,
        }
        existing = self.conn.execute(
            """SELECT *
               FROM template_core_research_runtime_dispatch_authorizations_v1
               WHERE runtime_request_id=?""",
            (request_document["runtime_request_id"],),
        ).fetchone()
        if existing is not None:
            self._verify_runtime_dispatch_authorization_row(existing, payload)
            return
        envelope = self.issuer.issue_audited(
            self.conn,
            payload,
            purpose="research.runtime-dispatch-authorization.v1",
            created_at=consumed_at,
        )
        fields = tuple(
            payload[key]
            for key in (
                "runtime_request_id", "request_hash", "start_intent_token",
                "operation_request_hash", "operation_idempotency_key",
                "workspace_id", "project_id", "task_id", "plan_id", "run_id",
                "actor_id", "agent_id", "input_event_id", "input_event_hash",
                "input_event_type", "input_ref", "input_artifact_id",
                "input_artifact_sha256", "role", "profile_id", "team_id",
                "provider", "model", "policy_hash", "output_schema_version",
                "output_schema_hash", "approval_id", "prepared_action_id",
                "action_hash", "permission_receipt_hash", "approval_expires_at",
                "prepared_action_expires_at", "consumed_at",
            )
        )
        self.conn.execute(
            """INSERT INTO template_core_research_runtime_dispatch_authorizations_v1(
                   runtime_request_id,request_hash,start_intent_token,
                   operation_request_hash,operation_idempotency_key,
                   workspace_id,project_id,task_id,plan_id,run_id,actor_id,
                   agent_id,input_event_id,input_event_hash,input_event_type,
                   input_ref,input_artifact_id,input_artifact_sha256,role,
                   profile_id,team_id,provider,model,policy_hash,
                   output_schema_version,output_schema_hash,approval_id,
                   prepared_action_id,action_hash,permission_receipt_hash,
                   approval_expires_at,
                   prepared_action_expires_at,consumed_at,
                   authorization_receipt_hash,receipt_json
               ) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
            (*fields, envelope["receipt_hash"], _json(envelope)),
        )
        changed = self.conn.execute(
            """UPDATE prepared_actions
               SET status='consumed',consumed_at=?,provider_side_effect_id=?
               WHERE action_id=? AND status='approved'""",
            (
                consumed_at,
                f"runtime:{request_document['runtime_request_id']}",
                resolved["prepared_action_id"],
            ),
        ).rowcount
        if changed != 1:
            raise ValueError("runtime dispatch PreparedAction was already consumed")

    @staticmethod
    def _runtime_dispatch_authorization_payload(
        row: sqlite3.Row,
    ) -> Mapping[str, Any]:
        return {
            key: row[key]
            for key in (
                "runtime_request_id", "request_hash", "start_intent_token",
                "operation_request_hash", "operation_idempotency_key",
                "workspace_id", "project_id", "task_id", "plan_id", "run_id",
                "actor_id", "agent_id", "input_event_id", "input_event_hash",
                "input_event_type", "input_ref", "input_artifact_id",
                "input_artifact_sha256", "role", "profile_id", "team_id",
                "provider", "model", "policy_hash", "output_schema_version",
                "output_schema_hash", "approval_id", "prepared_action_id",
                "action_hash", "permission_receipt_hash", "approval_expires_at",
                "prepared_action_expires_at", "consumed_at",
            )
        } | {"authorized": True}

    def _verify_runtime_dispatch_authorization_row(
        self, row: sqlite3.Row, payload: Mapping[str, Any],
    ) -> Mapping[str, Any]:
        if self._runtime_dispatch_authorization_payload(row) != dict(payload):
            raise ValueError("runtime dispatch authorization columns changed")
        envelope = json.loads(row["receipt_json"])
        self._verify_exact_core_receipt(
            envelope,
            purpose="research.runtime-dispatch-authorization.v1",
            bindings=payload,
            created_at=str(row["consumed_at"]),
            failure_code="research.runtime_dispatch_denied",
        )
        if (
            row["authorization_receipt_hash"] != envelope.get("receipt_hash")
            or row["receipt_json"] != _json(envelope)
        ):
            raise ValueError("runtime dispatch authorization receipt changed")
        return envelope

    def validate_runtime_resume_authority_locked(
        self,
        *,
        request: Mapping[str, Any],
        approval: Mapping[str, Any],
        prepared_action: Mapping[str, Any],
        consumed_at: str,
    ) -> None:
        """Recheck the complete Core graph inside runtime's writer transaction."""

        request_document = _runtime_request_document_from_row(request)
        consumed = datetime.fromisoformat(
            _require_aware_timestamp(
                consumed_at, "runtime resume consumed_at",
            ).replace("Z", "+00:00")
        )
        run = self.conn.execute(
            """SELECT workspace_id,task_id,agent_id,agent_plan_id
               FROM runs WHERE run_id=?""",
            (request_document["run_id"],),
        ).fetchone()
        if run is None:
            raise ValueError("runtime resume Run authority is missing")
        refs = CoreRefs(
            request_document["workspace_id"], request_document["project_id"],
            str(run["task_id"]), str(run["agent_plan_id"]),
            request_document["run_id"], request_document["agent_id"],
        )
        self._assert_core_references_with_run_statuses(
            workspace_id=refs.workspace_id,
            references={
                "project_id": refs.project_id, "task_id": refs.task_id,
                "plan_id": refs.plan_id, "run_id": refs.run_id,
                "actor_id": refs.actor_id,
            },
            allowed_run_statuses={"running"},
        )
        expected_action = {
            "workspace_id": refs.workspace_id, "task_id": refs.task_id,
            "run_id": refs.run_id, "requested_by_agent_id": refs.actor_id,
            "action_type": "template_runtime.resume",
            "target_resource": request_document["runtime_request_id"],
            "action_hash": request["pending_action_hash"], "status": "approved",
        }
        expected_approval = {
            "task_id": refs.task_id, "run_id": refs.run_id,
            "requested_by_agent_id": refs.actor_id, "decision": "approved",
            "subject_type": "template_runtime",
            "subject_id": request_document["runtime_request_id"],
            "subject_hash": request["pending_action_hash"],
        }
        if any(prepared_action[key] != value for key, value in expected_action.items()):
            raise ValueError("runtime resume PreparedAction scope changed")
        if any(approval[key] != value for key, value in expected_approval.items()):
            raise ValueError("runtime resume Approval scope changed")
        for value in (prepared_action["expires_at"], approval["expires_at"]):
            if value is not None and datetime.fromisoformat(
                _require_aware_timestamp(
                    value, "runtime resume expiry",
                ).replace("Z", "+00:00")
            ) <= consumed:
                raise ValueError("runtime resume authority expired before consumption")

        intent_token = canonical_hash({
            "operation": "resume",
            "runtime_request_id": request_document["runtime_request_id"],
            "request_hash": request["request_hash"],
            "checkpoint_ref": request["checkpoint_ref"],
            "action_hash": request["pending_action_hash"],
            "approval_id": approval["approval_id"],
            "prepared_action_id": prepared_action["action_id"],
        })
        payload = {
            "runtime_request_id": request_document["runtime_request_id"],
            "request_hash": request["request_hash"],
            "checkpoint_ref": request["checkpoint_ref"],
            "action_hash": request["pending_action_hash"],
            "resume_intent_token": intent_token,
            "approval_id": approval["approval_id"],
            "prepared_action_id": prepared_action["action_id"],
            "workspace_id": refs.workspace_id,
            "project_id": refs.project_id,
            "task_id": refs.task_id,
            "plan_id": refs.plan_id,
            "run_id": refs.run_id,
            "agent_id": refs.actor_id,
            "approval_expires_at": approval["expires_at"],
            "prepared_action_expires_at": prepared_action["expires_at"],
            "consumed_at": consumed_at,
            "authorized": True,
        }
        existing = self.conn.execute(
            """SELECT *
               FROM template_core_research_runtime_resume_authorizations_v1
               WHERE runtime_request_id=?""",
            (request_document["runtime_request_id"],),
        ).fetchone()
        if existing is not None:
            self._verify_runtime_resume_authorization_row(existing, payload)
            return
        envelope = self.issuer.issue_audited(
            self.conn,
            payload,
            purpose="research.runtime-resume-authorization.v1",
            created_at=consumed_at,
        )
        self.conn.execute(
            """INSERT INTO template_core_research_runtime_resume_authorizations_v1(
                   runtime_request_id,request_hash,checkpoint_ref,action_hash,
                   resume_intent_token,approval_id,prepared_action_id,
                   workspace_id,project_id,task_id,plan_id,run_id,agent_id,
                   approval_expires_at,prepared_action_expires_at,consumed_at,
                   authorization_receipt_hash,receipt_json
               ) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
            (
                payload["runtime_request_id"], payload["request_hash"],
                payload["checkpoint_ref"], payload["action_hash"],
                payload["resume_intent_token"], payload["approval_id"],
                payload["prepared_action_id"], payload["workspace_id"],
                payload["project_id"], payload["task_id"], payload["plan_id"],
                payload["run_id"], payload["agent_id"],
                payload["approval_expires_at"],
                payload["prepared_action_expires_at"], payload["consumed_at"],
                envelope["receipt_hash"], _json(envelope),
            ),
        )

    def _verify_runtime_resume_authorization_row(
        self, row: sqlite3.Row, payload: Mapping[str, Any],
    ) -> Mapping[str, Any]:
        column_bindings = {
            key: row[key]
            for key in (
                "runtime_request_id", "request_hash", "checkpoint_ref",
                "action_hash", "resume_intent_token", "approval_id",
                "prepared_action_id", "workspace_id", "project_id",
                "task_id", "plan_id", "run_id", "agent_id",
                "approval_expires_at", "prepared_action_expires_at",
                "consumed_at",
            )
        } | {"authorized": True}
        if column_bindings != dict(payload):
            raise ValueError("runtime resume authorization columns changed")
        envelope = json.loads(row["receipt_json"])
        self._verify_exact_core_receipt(
            envelope,
            purpose="research.runtime-resume-authorization.v1",
            bindings=payload,
            created_at=str(row["consumed_at"]),
            failure_code="research.runtime_resume_denied",
        )
        if (
            row["authorization_receipt_hash"] != envelope.get("receipt_hash")
            or row["receipt_json"] != _json(envelope)
        ):
            raise ValueError("runtime resume authorization receipt changed")
        return envelope

    def verify_runtime_resume_receipt_readback(
        self,
        *,
        runtime_request_id: str,
        checkpoint_ref: str,
        action_hash: str,
        receipt: Mapping[str, Any],
        approval_id: str,
        prepared_action_id: str,
    ) -> Mapping[str, Any]:
        """Atomically attest an exact v2 resume and any completed output."""

        failure_code = "research.runtime_resume_unverified"
        try:
            _require_lower_sha256(action_hash, "runtime resume action hash")
            supplied = _canonical_json_object(receipt)
            with _transaction_scope(
                self.conn, "research_runtime_resume_attestation", immediate=True,
            ):
                self.conn.execute(
                    """UPDATE template_core_research_runtime_resume_attestations_v1
                       SET runtime_receipt_id=runtime_receipt_id WHERE 0"""
                )
                request = self.conn.execute(
                    """SELECT * FROM template_runtime_requests_v1
                       WHERE runtime_request_id=?""",
                    (runtime_request_id,),
                ).fetchone()
                if request is None:
                    raise ValueError("runtime request is missing")
                request_document = _runtime_request_document_from_row(request)
                request_hash = _runtime_request_hash_from_row(request)
                if (
                    request["request_hash"] != request_hash
                    or request_document["template_id"] != "research_lab"
                    or request["checkpoint_ref"] != checkpoint_ref
                    or request["pending_action_hash"] != action_hash
                    or request["action_hash_consumed_at"] is None
                ):
                    raise ValueError("runtime resume request binding changed")
                rows = self.conn.execute(
                    """SELECT * FROM template_runtime_receipts_v1
                       WHERE runtime_request_id=? ORDER BY revision""",
                    (runtime_request_id,),
                ).fetchall()
                previous_hash: str | None = None
                documents: list[dict[str, Any]] = []
                for revision, row in enumerate(rows, 1):
                    document = _runtime_receipt_document_from_row(row)
                    if (
                        int(row["revision"]) != revision
                        or row["request_hash"] != request_hash
                        or row["previous_receipt_hash"] != previous_hash
                        or row["receipt_hash"]
                        != _runtime_receipt_hash_from_row(row, document)
                    ):
                        raise ValueError("runtime resume receipt chain changed")
                    documents.append(document)
                    previous_hash = str(row["receipt_hash"])
                if not documents or documents[-1] != supplied:
                    raise ValueError("runtime resume receipt is not latest exact readback")
                state = str(supplied["state"])
                if (
                    state not in {
                        "resuming", "uncertain", "reconciling", "running",
                        "completed", "failed", "cancelled",
                    }
                    or supplied["checkpoint_ref"] != checkpoint_ref
                    or supplied["approval_ids"] != [approval_id]
                    or supplied["provider"] != request_document["provider"]
                    or supplied["model"] != request_document["model"]
                    or supplied["output_schema_version"]
                    != request_document["expected_output_schema_version"]
                    or supplied["expected_output_schema"]
                    != request_document["expected_output_schema"]
                    or (
                        state == "completed"
                        and not supplied.get("output_ref")
                    )
                    or (
                        state != "completed"
                        and supplied.get("output_ref") is not None
                    )
                    or request["state"] != state
                ):
                    raise ValueError("runtime resume receipt authority changed")
                existing = self.conn.execute(
                    """SELECT *
                       FROM template_core_research_runtime_resume_attestations_v1
                       WHERE runtime_receipt_id=?""",
                    (supplied["runtime_receipt_id"],),
                ).fetchone()
                if existing is not None:
                    replay_payload = {
                        "runtime_request_id": runtime_request_id,
                        "checkpoint_ref": checkpoint_ref,
                        "action_hash": action_hash,
                        "runtime_receipt_hash": supplied["receipt_hash"],
                        "runtime_receipt_document_hash": canonical_hash(supplied),
                        "approval_id": approval_id,
                        "prepared_action_id": prepared_action_id,
                        "state": state,
                        "output_ref": supplied.get("output_ref"),
                        "output_committed": bool(existing["output_committed"]),
                        "outbox_receipt_hash": existing["outbox_receipt_hash"],
                        "output_attestation_receipt_hash": existing[
                            "output_attestation_receipt_hash"
                        ],
                        "runtime_output_commit_receipt_hash": existing[
                            "runtime_output_commit_receipt_hash"
                        ],
                        "verified": True,
                    }
                    envelope = self._verify_runtime_resume_attestation_row(
                        existing, replay_payload, str(supplied["created_at"]),
                    )
                    if state == "completed":
                        self._verify_completed_resume_replay_locked(
                            existing=existing, receipt=supplied,
                        )
                    elif (
                        replay_payload["output_committed"]
                        or any(
                            replay_payload[field] is not None
                            for field in (
                                "outbox_receipt_hash",
                                "output_attestation_receipt_hash",
                                "runtime_output_commit_receipt_hash",
                            )
                        )
                    ):
                        raise ValueError(
                            "noncompleted resume replay has output authority"
                        )
                    return envelope
                authorization = self.conn.execute(
                    """SELECT *
                       FROM template_core_research_runtime_resume_authorizations_v1
                       WHERE runtime_request_id=?""",
                    (runtime_request_id,),
                ).fetchone()
                if authorization is None:
                    raise ValueError(
                        "runtime resume consumed authorization is missing"
                    )
                authorization_payload = {
                    key: authorization[key]
                    for key in (
                        "runtime_request_id", "request_hash", "checkpoint_ref",
                        "action_hash", "resume_intent_token", "approval_id",
                        "prepared_action_id", "workspace_id", "project_id",
                        "task_id", "plan_id", "run_id", "agent_id",
                        "approval_expires_at", "prepared_action_expires_at",
                        "consumed_at",
                    )
                } | {"authorized": True}
                self._verify_runtime_resume_authorization_row(
                    authorization, authorization_payload,
                )
                if (
                    authorization["request_hash"] != request_hash
                    or authorization["checkpoint_ref"] != checkpoint_ref
                    or authorization["action_hash"] != action_hash
                    or authorization["approval_id"] != approval_id
                    or authorization["prepared_action_id"] != prepared_action_id
                ):
                    raise ValueError(
                        "runtime resume consumed authorization changed"
                    )
                intent = self.conn.execute(
                    """SELECT * FROM template_runtime_resume_intents_v1
                       WHERE runtime_request_id=?""",
                    (runtime_request_id,),
                ).fetchone()
                expected_token = canonical_hash({
                    "operation": "resume",
                    "runtime_request_id": runtime_request_id,
                    "request_hash": request_hash,
                    "checkpoint_ref": checkpoint_ref,
                    "action_hash": action_hash,
                    "approval_id": approval_id,
                    "prepared_action_id": prepared_action_id,
                })
                if (
                    intent is None
                    or intent["intent_contract_version"] != "runtime-resume-intent/v2"
                    or intent["resume_intent_token"] != expected_token
                    or intent["request_hash"] != request_hash
                    or intent["checkpoint_ref"] != checkpoint_ref
                    or intent["action_hash"] != action_hash
                    or intent["approval_id"] != approval_id
                    or intent["prepared_action_id"] != prepared_action_id
                ):
                    raise ValueError("runtime resume intent binding changed")
                expected_intent_status = {
                    "resuming": "dispatched",
                    "uncertain": "uncertain",
                    "reconciling": "reconciling",
                    "running": "accepted",
                    "completed": "finalized",
                    "failed": (
                        "cancel_uncertain"
                        if intent["desired_operation"] == "cancel"
                        else "finalized"
                    ),
                    "cancelled": (
                        "cancelled"
                        if intent["desired_operation"] == "cancel"
                        else "finalized"
                    ),
                }[state]
                owned_intent = state in {"resuming", "reconciling"}
                if (
                    intent["status"] != expected_intent_status
                    or (intent["owner_token"] is not None) != owned_intent
                    or (intent["owner_lease_expires_at"] is not None)
                    != owned_intent
                ):
                    raise ValueError("runtime resume intent state changed")
                if (
                    expected_intent_status in {"cancel_uncertain", "cancelled"}
                    and intent["desired_operation"] == "cancel"
                ):
                    cancel_intent = self.conn.execute(
                        """SELECT * FROM template_runtime_cancel_intents_v1
                           WHERE runtime_request_id=?""",
                        (runtime_request_id,),
                    ).fetchone()
                    expected_cancel_hash = canonical_hash({
                        "runtime_request_id": runtime_request_id,
                        "operation": "cancel",
                    })
                    expected_cancel_token = canonical_hash({
                        "runtime_request_id": runtime_request_id,
                        "request_hash": request_hash,
                        "action_hash": expected_cancel_hash,
                        "operation": "cancel",
                    })
                    if (
                        cancel_intent is None
                        or cancel_intent["request_hash"] != request_hash
                        or cancel_intent["action_hash"] != expected_cancel_hash
                        or cancel_intent["cancel_intent_token"]
                        != expected_cancel_token
                        or cancel_intent["status"] != (
                            "uncertain"
                            if expected_intent_status == "cancel_uncertain"
                            else "finalized"
                        )
                        or cancel_intent["owner_token"] is not None
                        or cancel_intent["owner_lease_expires_at"] is not None
                    ):
                        raise ValueError("runtime resume cancel intent changed")
                refs = CoreRefs(
                    str(authorization["workspace_id"]),
                    str(authorization["project_id"]),
                    str(authorization["task_id"]),
                    str(authorization["plan_id"]),
                    str(authorization["run_id"]),
                    str(authorization["agent_id"]),
                )
                if (
                    refs.workspace_id != request_document["workspace_id"]
                    or refs.project_id != request_document["project_id"]
                    or refs.run_id != request_document["run_id"]
                    or refs.actor_id != request_document["agent_id"]
                ):
                    raise ValueError(
                        "runtime resume authorization scope changed"
                    )
                consumed_time = datetime.fromisoformat(
                    str(authorization["consumed_at"]).replace("Z", "+00:00")
                )
                for value in (
                    authorization["prepared_action_expires_at"],
                    authorization["approval_expires_at"],
                ):
                    if value is not None and datetime.fromisoformat(
                        _require_aware_timestamp(
                            value, "runtime resume expiry",
                        ).replace("Z", "+00:00")
                    ) <= consumed_time:
                        raise ValueError(
                            "runtime resume authority expired before consumption"
                        )
                output_ref: str | None = None
                output_committed = False
                outbox_receipt_hash: str | None = None
                output_attestation_receipt_hash: str | None = None
                runtime_output_commit_receipt_hash: str | None = None
                if state == "completed":
                    output_ref = str(supplied["output_ref"])
                    artifact_id = _runtime_output_artifact_id(output_ref)
                    role_rows = self.conn.execute(
                        """SELECT DISTINCT role
                           FROM template_core_research_runtime_attestations_v1
                           WHERE runtime_request_id=?""",
                        (runtime_request_id,),
                    ).fetchall()
                    roles = {str(row["role"]) for row in role_rows}
                    if len(roles) != 1:
                        raise ValueError(
                            "completed resume has no unique prior role attestation"
                        )
                    role = next(iter(roles))
                    from templates.research_lab.runtime_team import (
                        DEFAULT_TEAM,
                        RESEARCH_OUTPUT_SCHEMAS,
                    )
                    steps = [step for step in DEFAULT_TEAM if step.role == role]
                    if len(steps) != 1:
                        raise ValueError("completed resume role is not frozen")
                    schema_version = steps[0].output_schema
                    schema = RESEARCH_OUTPUT_SCHEMAS.get(schema_version)
                    if (
                        schema is None
                        or schema_version
                        != request_document["expected_output_schema_version"]
                        or _canonical_json_object(schema)
                        != request_document["expected_output_schema"]
                    ):
                        raise ValueError("completed resume schema binding changed")
                    prior = self.conn.execute(
                        """SELECT *
                           FROM template_core_research_runtime_attestations_v1
                           WHERE runtime_request_id=? AND role=?
                           ORDER BY attested_at,runtime_receipt_id LIMIT 1""",
                        (runtime_request_id, role),
                    ).fetchone()
                    prior_receipt = next(
                        (
                            document for document in documents
                            if prior is not None
                            and document["runtime_receipt_id"]
                            == prior["runtime_receipt_id"]
                        ),
                        None,
                    )
                    if prior is None or prior_receipt is None:
                        raise ValueError("prior runtime role attestation is missing")
                    prior_payload = {
                        "runtime_receipt_id": prior_receipt["runtime_receipt_id"],
                        "runtime_request_id": runtime_request_id,
                        "workspace_id": request_document["workspace_id"],
                        "project_id": request_document["project_id"],
                        "template_id": "research_lab",
                        "profile_id": request_document["profile_id"],
                        "run_id": request_document["run_id"],
                        "agent_id": request_document["agent_id"],
                        "team_id": request_document["team_id"],
                        "role": role,
                        "request_hash": request_hash,
                        "runtime_receipt_hash": prior_receipt["receipt_hash"],
                        "runtime_receipt_document_hash": canonical_hash(
                            prior_receipt
                        ),
                        "policy_hash": request_document["policy_hash"],
                        "input_ref": request_document["input_ref"],
                        "provider": request_document["provider"],
                        "model": request_document["model"],
                        "output_schema_version": schema_version,
                        "expected_output_schema_hash": canonical_hash(schema),
                        "attested_at": prior_receipt["created_at"],
                        "verified": True,
                    }
                    self._verify_runtime_attestation_row(prior, prior_payload)
                    runtime_request = RuntimeRequest(**request_document)
                    self._verify_runtime_receipt_readback_locked(
                        request=runtime_request,
                        receipt=supplied,
                        role=role,
                        expected_output_schema_version=schema_version,
                        expected_output_schema=schema,
                        request_hash=request_hash,
                    )
                    output_commit = self.commit_runtime_domain_output_and_event(
                        request=runtime_request,
                        role=role,
                        output={
                            "output_ref": output_ref,
                            "artifact_id": artifact_id,
                        },
                        runtime_receipt_hash=supplied["receipt_hash"],
                        idempotency_key=_runtime_output_idempotency_key(
                            runtime_request_id, supplied["receipt_hash"],
                        ),
                    )
                    commit_payload = output_commit.get("payload")
                    if not isinstance(commit_payload, Mapping):
                        raise ValueError("completed resume output commit is invalid")
                    output_committed = commit_payload.get("committed") is True
                    outbox_receipt_hash = str(
                        commit_payload.get("outbox_receipt_hash") or ""
                    )
                    output_attestation_receipt_hash = str(
                        commit_payload.get(
                            "output_attestation_receipt_hash"
                        ) or ""
                    )
                    runtime_output_commit_receipt_hash = str(
                        output_commit.get("receipt_hash") or ""
                    )
                    if (
                        not output_committed
                        or any(
                            re.fullmatch(r"[0-9a-f]{64}", value) is None
                            for value in (
                                outbox_receipt_hash,
                                output_attestation_receipt_hash,
                                runtime_output_commit_receipt_hash,
                            )
                        )
                    ):
                        raise ValueError(
                            "completed resume output commit is incomplete"
                        )
                payload = {
                    "runtime_request_id": runtime_request_id,
                    "checkpoint_ref": checkpoint_ref,
                    "action_hash": action_hash,
                    "runtime_receipt_hash": supplied["receipt_hash"],
                    "runtime_receipt_document_hash": canonical_hash(supplied),
                    "approval_id": approval_id,
                    "prepared_action_id": prepared_action_id,
                    "state": state,
                    "output_ref": output_ref,
                    "output_committed": output_committed,
                    "outbox_receipt_hash": outbox_receipt_hash,
                    "output_attestation_receipt_hash": (
                        output_attestation_receipt_hash
                    ),
                    "runtime_output_commit_receipt_hash": (
                        runtime_output_commit_receipt_hash
                    ),
                    "verified": True,
                }
                envelope = self.issuer.issue_audited(
                    self.conn,
                    payload,
                    purpose="research.runtime-resume-receipt.v1",
                    created_at=str(supplied["created_at"]),
                )
                self.conn.execute(
                    """INSERT INTO template_core_research_runtime_resume_attestations_v1(
                           runtime_receipt_id,runtime_request_id,checkpoint_ref,
                           action_hash,runtime_receipt_hash,
                           runtime_receipt_document_hash,approval_id,
                           prepared_action_id,state,output_ref,output_committed,
                           outbox_receipt_hash,output_attestation_receipt_hash,
                           runtime_output_commit_receipt_hash,
                           attestation_receipt_hash,receipt_json,attested_at
                       ) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
                    (
                        supplied["runtime_receipt_id"], runtime_request_id,
                        checkpoint_ref, action_hash, supplied["receipt_hash"],
                        canonical_hash(supplied), approval_id, prepared_action_id,
                        state, output_ref, int(output_committed),
                        outbox_receipt_hash, output_attestation_receipt_hash,
                        runtime_output_commit_receipt_hash,
                        envelope["receipt_hash"], _json(envelope),
                        supplied["created_at"],
                    ),
                )
                row = self.conn.execute(
                    """SELECT *
                       FROM template_core_research_runtime_resume_attestations_v1
                       WHERE runtime_receipt_id=?""",
                    (supplied["runtime_receipt_id"],),
                ).fetchone()
                return self._verify_runtime_resume_attestation_row(
                    row, payload, str(supplied["created_at"]),
                )
        except ResearchError:
            raise
        except Exception as exc:
            raise ResearchError(
                failure_code,
                "MIS Core could not verify the exact runtime resume chain",
            ) from exc

    def _verify_completed_resume_replay_locked(
        self,
        *,
        existing: sqlite3.Row,
        receipt: Mapping[str, Any],
    ) -> None:
        """Verify immutable completed-output ledgers without live authority reads."""

        hashes = tuple(
            str(existing[field] or "")
            for field in (
                "outbox_receipt_hash",
                "output_attestation_receipt_hash",
                "runtime_output_commit_receipt_hash",
            )
        )
        if (
            not bool(existing["output_committed"])
            or any(re.fullmatch(r"[0-9a-f]{64}", value) is None for value in hashes)
        ):
            raise ValueError("completed resume replay output authority is incomplete")
        lifecycle = self.conn.execute(
            """SELECT * FROM template_core_research_runtime_attestations_v1
               WHERE runtime_receipt_id=?""",
            (receipt["runtime_receipt_id"],),
        ).fetchone()
        output_attestation = self.conn.execute(
            """SELECT *
               FROM template_core_research_runtime_output_attestations_v1
               WHERE runtime_receipt_id=?""",
            (receipt["runtime_receipt_id"],),
        ).fetchone()
        output_commit = self.conn.execute(
            """SELECT *
               FROM template_core_research_runtime_output_commits_v1
               WHERE commit_receipt_hash=?""",
            (existing["runtime_output_commit_receipt_hash"],),
        ).fetchone()
        if lifecycle is None or output_attestation is None or output_commit is None:
            raise ValueError("completed resume immutable ledger is incomplete")
        lifecycle_payload = {
            key: lifecycle[key]
            for key in (
                "runtime_receipt_id", "runtime_request_id", "workspace_id",
                "project_id", "template_id", "profile_id", "run_id",
                "agent_id", "team_id", "role", "request_hash",
                "runtime_receipt_hash", "runtime_receipt_document_hash",
                "policy_hash", "input_ref", "provider", "model",
                "output_schema_version", "expected_output_schema_hash",
                "attested_at",
            )
        } | {"verified": True}
        self._verify_runtime_attestation_row(lifecycle, lifecycle_payload)
        binding = {
            key: output_attestation[key]
            for key in (
                "runtime_receipt_id", "runtime_request_id", "request_hash",
                "runtime_receipt_hash", "runtime_receipt_document_hash",
                "workspace_id", "project_id", "task_id", "plan_id", "run_id",
                "agent_id", "role", "output_ref", "artifact_id", "media_type",
                "content_sha256", "size_bytes", "artifact_created_at",
                "content_ingested_at", "output_schema_version",
                "output_schema_hash", "structured_output_hash", "attested_at",
            )
        } | {"verified": True}
        output_envelope = self._verify_runtime_output_attestation_locked(
            output_attestation, binding,
        )
        loaded = {
            "runtime_request_id": output_commit["runtime_request_id"],
            "runtime_receipt_id": output_commit["runtime_receipt_id"],
            "runtime_receipt_hash": output_commit["runtime_receipt_hash"],
            "runtime_receipt_created_at": receipt["created_at"],
            "workspace_id": output_commit["workspace_id"],
            "project_id": output_commit["project_id"],
            "task_id": output_commit["task_id"],
            "plan_id": output_commit["plan_id"],
            "run_id": output_commit["run_id"],
            "agent_id": output_commit["agent_id"],
            "role": output_commit["role"],
            "output_ref": output_commit["output_ref"],
            "artifact_id": output_commit["artifact_id"],
            "media_type": output_commit["media_type"],
            "sha256": output_commit["content_sha256"],
            "size_bytes": output_commit["size_bytes"],
            "output_schema": output_commit["output_schema_version"],
            "output_schema_hash": output_commit["output_schema_hash"],
            "structured_output_hash": output_commit["structured_output_hash"],
            "output_attestation_receipt_hash": output_attestation[
                "attestation_receipt_hash"
            ],
        }
        aggregate = self._verify_runtime_output_commit_row(output_commit, loaded)
        if (
            lifecycle["runtime_request_id"] != existing["runtime_request_id"]
            or lifecycle["runtime_receipt_hash"] != receipt["receipt_hash"]
            or lifecycle["runtime_receipt_document_hash"]
            != canonical_hash(receipt)
            or lifecycle["role"] != output_attestation["role"]
            or output_attestation["runtime_request_id"]
            != existing["runtime_request_id"]
            or output_attestation["runtime_receipt_hash"]
            != receipt["receipt_hash"]
            or output_attestation["runtime_receipt_document_hash"]
            != canonical_hash(receipt)
            or output_attestation["output_ref"] != existing["output_ref"]
            or output_attestation["attestation_receipt_hash"]
            != existing["output_attestation_receipt_hash"]
            or output_envelope.get("receipt_hash")
            != existing["output_attestation_receipt_hash"]
            or output_commit["runtime_request_id"]
            != existing["runtime_request_id"]
            or output_commit["runtime_receipt_id"]
            != receipt["runtime_receipt_id"]
            or output_commit["runtime_receipt_hash"] != receipt["receipt_hash"]
            or output_commit["output_ref"] != existing["output_ref"]
            or output_commit["outbox_receipt_hash"]
            != existing["outbox_receipt_hash"]
            or output_attestation["attestation_receipt_hash"]
            != existing["output_attestation_receipt_hash"]
            or output_commit["commit_receipt_hash"]
            != existing["runtime_output_commit_receipt_hash"]
            or aggregate.get("receipt_hash")
            != existing["runtime_output_commit_receipt_hash"]
        ):
            raise ValueError("completed resume immutable ledger binding changed")

    def _verify_runtime_resume_attestation_row(
        self,
        row: sqlite3.Row,
        payload: Mapping[str, Any],
        created_at: str,
    ) -> Mapping[str, Any]:
        column_bindings = {
            "runtime_request_id": row["runtime_request_id"],
            "checkpoint_ref": row["checkpoint_ref"],
            "action_hash": row["action_hash"],
            "runtime_receipt_hash": row["runtime_receipt_hash"],
            "runtime_receipt_document_hash": row["runtime_receipt_document_hash"],
            "approval_id": row["approval_id"],
            "prepared_action_id": row["prepared_action_id"],
            "state": row["state"],
            "output_ref": row["output_ref"],
            "output_committed": bool(row["output_committed"]),
            "outbox_receipt_hash": row["outbox_receipt_hash"],
            "output_attestation_receipt_hash": row[
                "output_attestation_receipt_hash"
            ],
            "runtime_output_commit_receipt_hash": row[
                "runtime_output_commit_receipt_hash"
            ],
            "verified": True,
        }
        if column_bindings != dict(payload):
            raise ValueError("runtime resume attestation columns changed")
        envelope = json.loads(row["receipt_json"])
        self._verify_exact_core_receipt(
            envelope,
            purpose="research.runtime-resume-receipt.v1",
            bindings=payload,
            created_at=created_at,
            failure_code="research.runtime_resume_unverified",
        )
        if (
            row["attestation_receipt_hash"] != envelope.get("receipt_hash")
            or row["receipt_json"] != _json(envelope)
            or row["attested_at"] != created_at
        ):
            raise ValueError("runtime resume attestation receipt changed")
        return envelope

    def _migrate_research_memory_candidate_hashes_v1(self) -> None:
        """Add deterministic integrity hashes to provisional candidate rows."""
        migrate_research_memory_candidate_hashes_v1(self.conn)

    def _migrate_domain_record_history_schema_v1(self) -> None:
        """Replace the provisional hash-only table with the exact snapshot schema."""

        columns = {
            row["name"]
            for row in self.conn.execute(
                "PRAGMA table_info(template_domain_record_history_v1)"
            ).fetchall()
        }
        required = {"anchor_type", "value_json", "audit_id", "receipt_json"}
        if required.issubset(columns):
            return
        self.conn.execute("SAVEPOINT migrate_domain_record_history_schema_v1")
        try:
            self.conn.execute("DROP TRIGGER IF EXISTS trg_template_domain_record_history_no_update")
            self.conn.execute("DROP TRIGGER IF EXISTS trg_template_domain_record_history_no_delete")
            self.conn.execute(
                "ALTER TABLE template_domain_record_history_v1 RENAME TO template_domain_record_history_v1_provisional"
            )
            self.conn.execute(
                """CREATE TABLE template_domain_record_history_v1 (
                    workspace_id TEXT NOT NULL,project_id TEXT NOT NULL,
                    namespace TEXT NOT NULL,kind TEXT NOT NULL,record_id TEXT NOT NULL,
                    version INTEGER NOT NULL CHECK(version >= 1),
                    anchor_type TEXT NOT NULL CHECK(anchor_type IN ('genesis','legacy_snapshot','revision')),
                    value_json TEXT NOT NULL,value_hash TEXT NOT NULL,
                    previous_history_hash TEXT NOT NULL,history_hash TEXT NOT NULL,
                    audit_id TEXT,receipt_json TEXT,updated_at TEXT NOT NULL,
                    PRIMARY KEY(workspace_id,project_id,namespace,kind,record_id,version),
                    UNIQUE(history_hash)
                )"""
            )
            # Preserve the provisional hash-only rows as non-authoritative evidence.
            # They cannot truthfully be upgraded into exact snapshots.
            self.conn.execute(
                """CREATE TRIGGER trg_template_domain_record_history_no_update
                   BEFORE UPDATE ON template_domain_record_history_v1 BEGIN
                     SELECT RAISE(ABORT, 'Research record history is append-only');
                   END"""
            )
            self.conn.execute(
                """CREATE TRIGGER trg_template_domain_record_history_no_delete
                   BEFORE DELETE ON template_domain_record_history_v1 BEGIN
                     SELECT RAISE(ABORT, 'Research record history is append-only');
                   END"""
            )
            self.conn.execute("RELEASE SAVEPOINT migrate_domain_record_history_schema_v1")
        except Exception:
            self.conn.execute("ROLLBACK TO SAVEPOINT migrate_domain_record_history_schema_v1")
            self.conn.execute("RELEASE SAVEPOINT migrate_domain_record_history_schema_v1")
            raise

    def _validate_all_domain_record_histories_v1(self) -> None:
        current_rows = self.conn.execute(
            """SELECT workspace_id,project_id,namespace,kind,record_id,version,
                      value_json,value_hash,updated_at
               FROM template_domain_records_v1 WHERE namespace='research_lab'
               ORDER BY workspace_id,project_id,kind,record_id"""
        ).fetchall()
        for current in current_rows:
            self._validate_domain_record_history_v1(current)
        orphan = self.conn.execute(
            """SELECT 1 FROM template_domain_record_history_v1 AS h
               WHERE h.namespace='research_lab'
                 AND NOT EXISTS (
                   SELECT 1 FROM template_domain_records_v1 AS r
                   WHERE r.workspace_id=h.workspace_id
                     AND r.project_id=h.project_id
                     AND r.namespace=h.namespace
                     AND r.kind=h.kind
                     AND r.record_id=h.record_id
                 ) LIMIT 1"""
        ).fetchone()
        if orphan is not None:
            raise ValueError("Research record history contains an orphan chain")

    def _validate_domain_record_history_v1(self, current: sqlite3.Row) -> None:
        rows = self.conn.execute(
            """SELECT version,anchor_type,value_json,value_hash,
                      previous_history_hash,history_hash,audit_id,receipt_json,updated_at
               FROM template_domain_record_history_v1
               WHERE workspace_id=? AND project_id=? AND namespace=?
                 AND kind=? AND record_id=? ORDER BY version""",
            (
                current["workspace_id"], current["project_id"], current["namespace"],
                current["kind"], current["record_id"],
            ),
        ).fetchall()
        if not rows:
            raise ValueError("Research record history is missing")
        first_type = str(rows[0]["anchor_type"] or "")
        if first_type not in {"genesis", "legacy_snapshot"}:
            raise ValueError("Research record history anchor is invalid")
        expected_version = 1 if first_type == "genesis" else int(rows[0]["version"])
        previous_hash = "genesis" if first_type == "genesis" else "legacy_snapshot"
        for index, row in enumerate(rows):
            version = int(row["version"])
            anchor_type = str(row["anchor_type"] or "")
            if (
                version != expected_version
                or anchor_type != (first_type if index == 0 else "revision")
                or row["previous_history_hash"] != previous_hash
            ):
                raise ValueError("Research record history revision chain is discontinuous")
            try:
                value = json.loads(row["value_json"])
            except (TypeError, ValueError) as exc:
                raise ValueError("Research record history snapshot is invalid") from exc
            if not isinstance(value, Mapping) or canonical_hash(value) != row["value_hash"]:
                raise ValueError("Research record history snapshot hash is invalid")
            document = {
                "workspace_id": current["workspace_id"],
                "project_id": current["project_id"],
                "namespace": current["namespace"],
                "kind": current["kind"],
                "record_id": current["record_id"],
                "version": version,
                "anchor_type": anchor_type,
                "value_json": row["value_json"],
                "value_hash": row["value_hash"],
                "previous_history_hash": row["previous_history_hash"],
                "updated_at": row["updated_at"],
            }
            if canonical_hash(document) != row["history_hash"]:
                raise ValueError("Research record history hash is invalid")
            if anchor_type == "legacy_snapshot":
                if row["audit_id"] is not None or row["receipt_json"] is not None:
                    raise ValueError("Research legacy history has a false receipt")
            else:
                try:
                    receipt = json.loads(row["receipt_json"])
                    payload = receipt["payload"]
                    proof = receipt["proof"]
                except (TypeError, ValueError, KeyError) as exc:
                    raise ValueError("Research record history receipt is invalid") from exc
                bindings = {
                    "workspace_id": current["workspace_id"],
                    "project_id": current["project_id"],
                    "namespace": current["namespace"],
                    "kind": current["kind"],
                    "record_id": current["record_id"],
                    "version": version,
                    "value": value,
                    "value_hash": row["value_hash"],
                    "history_anchor_type": anchor_type,
                    "previous_history_hash": row["previous_history_hash"],
                    "history_hash": row["history_hash"],
                    "committed": True,
                }
                audit = self.conn.execute(
                    """SELECT purpose,payload_hash,key_id,created_at
                       FROM template_core_receipt_audit_v1 WHERE audit_id=?""",
                    (row["audit_id"],),
                ).fetchone()
                if (
                    not isinstance(payload, Mapping)
                    or any(payload.get(key) != expected for key, expected in bindings.items())
                    or payload.get("audit_id") != row["audit_id"]
                    or proof.get("purpose") != "research.domain-record-commit.v1"
                    or proof.get("payload_sha256") != canonical_hash(payload)
                    or receipt.get("receipt_hash")
                    != canonical_hash({"payload": payload, "proof": proof})
                    or audit is None
                    or tuple(audit) != (
                        "research.domain-record-commit.v1", canonical_hash(payload),
                        proof.get("key_id"), row["updated_at"],
                    )
                ):
                    raise ValueError("Research record history receipt binding is invalid")
            expected_version += 1
            previous_hash = str(row["history_hash"])
        latest = rows[-1]
        if (
            int(latest["version"]) != int(current["version"])
            or latest["value_hash"] != current["value_hash"]
            or latest["value_json"] != current["value_json"]
            or latest["updated_at"] != current["updated_at"]
        ):
            raise ValueError("Research record history does not bind the current snapshot")

    def _migrate_domain_record_history_v1(self) -> None:
        """Anchor pre-history Research rows without inventing missing revisions."""

        self.conn.execute("SAVEPOINT migrate_template_domain_record_history_v1")
        try:
            rows = self.conn.execute(
                """SELECT r.workspace_id,r.project_id,r.namespace,r.kind,r.record_id,
                          r.version,r.value_json,r.value_hash,r.updated_at
                   FROM template_domain_records_v1 AS r
                   WHERE r.namespace='research_lab'
                     AND NOT EXISTS (
                       SELECT 1 FROM template_domain_record_history_v1 AS h
                       WHERE h.workspace_id=r.workspace_id
                         AND h.project_id=r.project_id
                         AND h.namespace=r.namespace
                         AND h.kind=r.kind
                         AND h.record_id=r.record_id
                     )
                   ORDER BY r.workspace_id,r.project_id,r.kind,r.record_id"""
            ).fetchall()
            for row in rows:
                try:
                    version = int(row["version"])
                except (TypeError, ValueError) as exc:
                    raise ValueError(
                        "Research legacy record has an invalid Core version"
                    ) from exc
                if version < 1 or re.fullmatch(
                    r"[0-9a-f]{64}", str(row["value_hash"] or "")
                ) is None:
                    raise ValueError(
                        "Research legacy record cannot form an integrity anchor"
                    )
                document = {
                    "workspace_id": row["workspace_id"],
                    "project_id": row["project_id"],
                    "namespace": row["namespace"],
                    "kind": row["kind"],
                    "record_id": row["record_id"],
                    "version": version,
                    "anchor_type": "legacy_snapshot",
                    "value_json": row["value_json"],
                    "value_hash": row["value_hash"],
                    "previous_history_hash": "legacy_snapshot",
                    "updated_at": row["updated_at"],
                }
                self.conn.execute(
                    """INSERT INTO template_domain_record_history_v1(
                           workspace_id,project_id,namespace,kind,record_id,
                           version,anchor_type,value_json,value_hash,
                           previous_history_hash,history_hash,audit_id,receipt_json,
                           updated_at
                       ) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
                    (
                        row["workspace_id"], row["project_id"], row["namespace"],
                        row["kind"], row["record_id"], version,
                        "legacy_snapshot", row["value_json"], row["value_hash"],
                        "legacy_snapshot", canonical_hash(document), None, None,
                        row["updated_at"],
                    ),
                )
            self.conn.execute("RELEASE SAVEPOINT migrate_template_domain_record_history_v1")
        except Exception:
            self.conn.execute("ROLLBACK TO SAVEPOINT migrate_template_domain_record_history_v1")
            self.conn.execute("RELEASE SAVEPOINT migrate_template_domain_record_history_v1")
            raise

    def _migrate_research_operations_v1(self) -> None:
        columns = {
            row["name"]
            for row in self.conn.execute(
                "PRAGMA table_info(template_research_operations_v1)"
            ).fetchall()
        }
        required = {
            "owner_token", "owner_lease_expires_at", "receipt_json",
            "staged_result_json", "staged_result_hash",
        }
        if required.issubset(columns):
            return
        self.conn.execute("SAVEPOINT migrate_template_research_operations_v1")
        try:
            self.conn.execute(
                "ALTER TABLE template_research_operations_v1 RENAME TO template_research_operations_v1_legacy"
            )
            self.conn.execute(
                """CREATE TABLE template_research_operations_v1 (
                    request_hash TEXT PRIMARY KEY,
                    workspace_id TEXT NOT NULL,
                    project_id TEXT NOT NULL,
                    run_id TEXT NOT NULL,
                    operation TEXT NOT NULL,
                    idempotency_key TEXT NOT NULL,
                    request_json TEXT NOT NULL,
                    status TEXT NOT NULL CHECK(status IN ('executing','committed','uncertain','reconciling')),
                    owner_token TEXT,
                    owner_lease_expires_at TEXT,
                    staged_result_json TEXT,
                    staged_result_hash TEXT,
                    result_json TEXT,
                    receipt_json TEXT,
                    prepared_at TEXT NOT NULL,
                    committed_at TEXT,
                    UNIQUE(workspace_id,operation,idempotency_key)
                )"""
            )
            legacy_columns = {
                row["name"]
                for row in self.conn.execute(
                    "PRAGMA table_info(template_research_operations_v1_legacy)"
                ).fetchall()
            }
            receipt_expression = "receipt_json" if "receipt_json" in legacy_columns else "NULL"
            self.conn.execute(
                f"""INSERT INTO template_research_operations_v1(
                       request_hash,workspace_id,project_id,run_id,operation,
                       idempotency_key,request_json,status,owner_token,
                       owner_lease_expires_at,staged_result_json,
                       staged_result_hash,result_json,receipt_json,
                       prepared_at,committed_at
                   )
                   SELECT request_hash,workspace_id,project_id,run_id,operation,
                          idempotency_key,request_json,
                          CASE
                            WHEN status='committed' AND {receipt_expression} IS NOT NULL
                              THEN 'committed'
                            ELSE 'uncertain'
                          END,
                          NULL,NULL,NULL,NULL,result_json,{receipt_expression},
                          prepared_at,committed_at
                   FROM template_research_operations_v1_legacy"""
            )
            self.conn.execute("DROP TABLE template_research_operations_v1_legacy")
            self.conn.execute("RELEASE SAVEPOINT migrate_template_research_operations_v1")
        except Exception:
            self.conn.execute("ROLLBACK TO SAVEPOINT migrate_template_research_operations_v1")
            self.conn.execute("RELEASE SAVEPOINT migrate_template_research_operations_v1")
            raise

    def register_project(
        self, *, workspace_id: str, project_id: str, created_at: str
    ) -> None:
        self.conn.execute(
            """INSERT INTO template_core_projects_v1(
                   workspace_id,project_id,status,created_at
               ) VALUES(?,?,'active',?)
               ON CONFLICT(workspace_id,project_id) DO NOTHING""",
            (workspace_id, project_id, created_at),
        )

    def register_verified_artifact_content(
        self,
        *,
        refs: CoreRefs,
        artifact_id: str,
        media_type: str,
        content: bytes,
        ingested_at: str,
    ) -> Mapping[str, Any]:
        """Bind trusted UTF-8 bytes to existing Core Artifact metadata.

        This is a Core ingestion primitive, not an HTTP operation.  The caller
        must own the surrounding transaction so content can never become
        durable independently from its higher-level governed action.
        """

        if not self.conn.in_transaction:
            raise RuntimeError(
                "Research artifact content registration requires a caller transaction"
            )
        if re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_.:-]{0,127}", artifact_id) is None:
            raise ValueError("Research Artifact ID is invalid")
        if media_type not in _RESEARCH_ARTIFACT_TEXT_MEDIA_TYPES:
            raise ValueError("Research Artifact media type is not allowed")
        if not isinstance(content, bytes):
            raise TypeError("Research Artifact content must be exact bytes")
        if not 1 <= len(content) <= _RESEARCH_ARTIFACT_CONTENT_LIMIT:
            raise ValueError("Research Artifact content size is out of bounds")
        try:
            text = content.decode("utf-8", errors="strict")
        except UnicodeDecodeError as exc:
            raise ValueError("Research Artifact content must be strict UTF-8") from exc
        if "\x00" in text:
            raise ValueError("Research Artifact content contains a NUL character")
        reject_sensitive_text(text, path="research_artifact.content")
        _require_aware_timestamp(ingested_at, "ingested_at")
        content_sha256 = hashlib.sha256(content).hexdigest()
        self._require_verified_artifact_metadata(
            refs=refs,
            artifact_id=artifact_id,
            expected_sha256=content_sha256,
            expected_media_type=media_type,
        )
        value = {
            "workspace_id": refs.workspace_id,
            "project_id": refs.project_id,
            "task_id": refs.task_id,
            "run_id": refs.run_id,
            "artifact_id": artifact_id,
            "media_type": media_type,
            "encoding": "utf-8",
            "content_sha256": content_sha256,
            "size_bytes": len(content),
            "ingested_at": ingested_at,
        }
        with self._atomic("research_artifact_content_register"):
            existing = self.conn.execute(
                """SELECT * FROM template_core_research_artifact_content_v1
                   WHERE workspace_id=? AND project_id=? AND artifact_id=?""",
                (refs.workspace_id, refs.project_id, artifact_id),
            ).fetchone()
            if existing is None:
                self.conn.execute(
                    """INSERT INTO template_core_research_artifact_content_v1(
                           workspace_id,project_id,task_id,run_id,artifact_id,
                           media_type,encoding,content_blob,content_sha256,
                           size_bytes,ingested_at
                       ) VALUES(?,?,?,?,?,?, 'utf-8',?,?,?,?)""",
                    (
                        refs.workspace_id,
                        refs.project_id,
                        refs.task_id,
                        refs.run_id,
                        artifact_id,
                        media_type,
                        sqlite3.Binary(content),
                        content_sha256,
                        len(content),
                        ingested_at,
                    ),
                )
            else:
                observed = dict(existing)
                if (
                    bytes(observed.pop("content_blob")) != content
                    or observed != value
                ):
                    raise ValueError("Research Artifact content is immutable")
            readback = self._read_artifact_content_row(
                refs=refs, artifact_id=artifact_id,
            )
            if readback is None or readback["text"] != text:
                raise ValueError("Research Artifact content exact readback failed")
        return {key: readback[key] for key in value}

    def ensure_artifact_authority_projection(
        self,
        *,
        refs: CoreRefs,
        artifact_id: str,
        expected_sha256: str,
        expected_media_type: str,
        created_at: str,
    ) -> Mapping[str, Any]:
        """Project an existing base-Core Artifact into Research scope exactly once."""

        if not self.conn.in_transaction:
            raise RuntimeError(
                "Research Artifact authority projection requires a caller transaction"
            )
        if (
            re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_.:-]{0,127}", artifact_id) is None
            or expected_media_type not in _RESEARCH_ARTIFACT_TEXT_MEDIA_TYPES
        ):
            raise ValueError("Research Artifact authority projection is invalid")
        _require_lower_sha256(expected_sha256, "artifact content sha256")
        _require_aware_timestamp(created_at, "artifact created_at")
        self.assert_core_references(
            workspace_id=refs.workspace_id,
            references={
                "project_id": refs.project_id,
                "task_id": refs.task_id,
                "plan_id": refs.plan_id,
                "run_id": refs.run_id,
                "actor_id": refs.actor_id,
            },
        )
        artifact = self.conn.execute(
            "SELECT * FROM artifacts WHERE artifact_id=?", (artifact_id,),
        ).fetchone()
        if (
            artifact is None
            or artifact["task_id"] != refs.task_id
            or artifact["run_id"] != refs.run_id
            or artifact["artifact_type"] != "research_artifact"
            or artifact["content_hash"] != expected_sha256
            or artifact["created_at"] != created_at
        ):
            raise ResearchError(
                "research.artifact_core_readback_invalid",
                "base Core Artifact does not exactly bind Research content metadata",
            )
        payload = {
            "workspace_id": refs.workspace_id,
            "project_id": refs.project_id,
            "task_id": refs.task_id,
            "run_id": refs.run_id,
            "artifact_id": artifact_id,
            "sha256": expected_sha256,
            "sha256_verified": True,
            "media_type": expected_media_type,
        }
        payload_hash = canonical_hash(payload)
        existing = self.conn.execute(
            """SELECT workspace_id,project_id,payload_json,payload_hash,status,created_at
               FROM template_core_research_authority_v1
               WHERE authority_kind='artifact' AND record_id=?""",
            (artifact_id,),
        ).fetchall()
        if existing:
            if len(existing) != 1:
                raise ResearchError(
                    "research.artifact_core_readback_invalid",
                    "Research Artifact authority projection is ambiguous",
                )
            row = existing[0]
            if (
                row["workspace_id"] != refs.workspace_id
                or row["project_id"] != refs.project_id
                or row["status"] != "active"
                or row["payload_hash"] != payload_hash
                or row["payload_json"] != _json(payload)
                or row["created_at"] != created_at
            ):
                raise ResearchError(
                    "research.artifact_authority_conflict",
                    "Research Artifact authority projection is immutable",
                )
            return payload
        self.conn.execute(
            """INSERT INTO template_core_research_authority_v1(
                   workspace_id,project_id,authority_kind,record_id,payload_json,
                   payload_hash,status,created_at
               ) VALUES(?,?,'artifact',?,?,?,'active',?)""",
            (
                refs.workspace_id, refs.project_id, artifact_id, _json(payload),
                payload_hash, created_at,
            ),
        )
        return payload

    def resolve_research_project_scope(
        self, *, workspace_id: str, task_id: str, run_id: str,
    ) -> str:
        """Resolve one Research project from hash-verified domain records."""

        try:
            rows = self.conn.execute(
                """SELECT workspace_id,project_id,namespace,kind,record_id,version,
                          value_json,value_hash,updated_at
                   FROM template_domain_records_v1
                   WHERE workspace_id=? AND namespace='research_lab'
                     AND json_valid(value_json)=1
                     AND json_extract(value_json,'$.run_id')=?
                     AND json_extract(value_json,'$.task_id')=?
                   ORDER BY project_id,kind,record_id""",
                (workspace_id, run_id, task_id),
            ).fetchall()
        except sqlite3.Error as exc:
            raise ResearchError(
                "research.artifact_project_scope_invalid",
                "Research Artifact project scope could not be read safely",
            ) from exc
        projects: set[str] = set()
        for row in rows:
            try:
                value = json.loads(row["value_json"])
                self._validate_domain_record_history_v1(row)
            except (TypeError, ValueError, json.JSONDecodeError) as exc:
                raise ResearchError(
                    "research.artifact_project_scope_integrity_invalid",
                    "Research Artifact project scope failed canonical readback",
                ) from exc
            if (
                not isinstance(value, Mapping)
                or canonical_hash(value) != row["value_hash"]
                or value.get("workspace_id") != workspace_id
                or value.get("project_id") != row["project_id"]
                or value.get("task_id") != task_id
                or value.get("run_id") != run_id
            ):
                raise ResearchError(
                    "research.artifact_project_scope_integrity_invalid",
                    "Research Artifact project scope failed canonical readback",
                )
            projects.add(str(row["project_id"]))
        if len(projects) != 1:
            raise ResearchError(
                "research.artifact_project_scope_invalid",
                "Research Artifact requires one Core-derived Research project scope",
            )
        return next(iter(projects))

    def commit_literature_search_artifacts(
        self,
        *,
        refs: CoreRefs,
        request_hash: str,
        results_hash: str,
        items: Sequence[Mapping[str, Any]],
        idempotency_key: str,
    ) -> Mapping[str, Any]:
        """Atomically materialize safe Crossref metadata as Core Artifacts.

        The port intentionally receives neither the search query nor the raw
        Crossref response.  Every accepted item is an exact, bounded safe
        projection and is committed with the audited receipt in one Core
        transaction.  Exact replay returns the original receipt; any changed
        request, result, idempotency, Artifact, or authority binding fails
        closed.
        """

        _require_lower_sha256(request_hash, "literature request hash")
        _require_lower_sha256(results_hash, "literature results hash")
        if (
            not isinstance(idempotency_key, str)
            or _RESEARCH_SAFE_ID.fullmatch(idempotency_key) is None
        ):
            raise ResearchError(
                "research.idempotency_key_invalid",
                "literature idempotency key is invalid",
            )
        safe_items = _validate_literature_metadata_items(items)
        if canonical_hash(list(safe_items)) != results_hash:
            raise ResearchError(
                "research.literature_results_hash_mismatch",
                "literature results hash does not bind the safe metadata",
            )
        expected_refs = [
            {
                "artifact_id": _literature_artifact_id(
                    refs=refs,
                    request_hash=request_hash,
                    metadata_hash=str(item["metadata_hash"]),
                ),
                "metadata_hash": str(item["metadata_hash"]),
            }
            for item in safe_items
        ]
        transaction = (
            nullcontext()
            if self.conn.in_transaction
            else _transaction_scope(
                self.conn, "research_literature_artifacts", immediate=True,
            )
        )
        with transaction:
            self.assert_core_references(
                workspace_id=refs.workspace_id,
                references={
                    "project_id": refs.project_id,
                    "task_id": refs.task_id,
                    "plan_id": refs.plan_id,
                    "run_id": refs.run_id,
                    "actor_id": refs.actor_id,
                },
            )
            by_idempotency = self.conn.execute(
                """SELECT * FROM template_core_research_literature_searches_v1
                   WHERE workspace_id=? AND idempotency_key=?""",
                (refs.workspace_id, idempotency_key),
            ).fetchone()
            by_request = self.conn.execute(
                """SELECT * FROM template_core_research_literature_searches_v1
                   WHERE request_hash=?""",
                (request_hash,),
            ).fetchone()
            if by_idempotency is not None or by_request is not None:
                if (
                    by_idempotency is None
                    or by_request is None
                    or by_idempotency["request_hash"] != request_hash
                    or by_request["request_hash"] != request_hash
                ):
                    raise ResearchError(
                        "research.literature_artifact_idempotency_conflict",
                        "literature request or idempotency key is already bound",
                    )
                return self._read_literature_artifact_receipt(
                    refs=refs,
                    row=by_request,
                    request_hash=request_hash,
                    results_hash=results_hash,
                    idempotency_key=idempotency_key,
                    items=safe_items,
                    expected_refs=expected_refs,
                )

            committed_at = _utc_now()
            for item, artifact_ref in zip(safe_items, expected_refs, strict=True):
                artifact_id = artifact_ref["artifact_id"]
                if self.conn.execute(
                    "SELECT 1 FROM artifacts WHERE artifact_id=?", (artifact_id,),
                ).fetchone() is not None:
                    raise ResearchError(
                        "research.literature_artifact_id_conflict",
                        "generated literature Artifact ID is already in use",
                    )
                if self.conn.execute(
                    """SELECT 1 FROM template_core_research_authority_v1
                       WHERE authority_kind='artifact' AND record_id=?""",
                    (artifact_id,),
                ).fetchone() is not None:
                    raise ResearchError(
                        "research.literature_artifact_id_conflict",
                        "generated literature Artifact authority is already in use",
                    )
                artifact = _literature_base_artifact(
                    refs=refs, artifact_id=artifact_id, item=item,
                    committed_at=committed_at,
                )
                self.conn.execute(
                    """INSERT INTO artifacts(
                           artifact_id,task_id,run_id,artifact_type,title,uri,
                           summary,content_hash,created_at
                       ) VALUES(?,?,?,?,?,?,?,?,?)""",
                    tuple(artifact[field] for field in (
                        "artifact_id", "task_id", "run_id", "artifact_type",
                        "title", "uri", "summary", "content_hash", "created_at",
                    )),
                )
                authority = _literature_artifact_authority(
                    refs=refs, artifact_id=artifact_id, item=item,
                )
                self.conn.execute(
                    """INSERT INTO template_core_research_authority_v1(
                           workspace_id,project_id,authority_kind,record_id,
                           payload_json,payload_hash,status,created_at
                       ) VALUES(?,?,'artifact',?,?,?,'active',?)""",
                    (
                        refs.workspace_id, refs.project_id, artifact_id,
                        _json(authority), canonical_hash(authority), committed_at,
                    ),
                )

            receipt = self.issuer.issue_audited(
                self.conn,
                {
                    "workspace_id": refs.workspace_id,
                    "project_id": refs.project_id,
                    "task_id": refs.task_id,
                    "run_id": refs.run_id,
                    "request_hash": request_hash,
                    "results_hash": results_hash,
                    "idempotency_key": idempotency_key,
                    "committed": True,
                    "artifact_refs": expected_refs,
                    "committed_at": committed_at,
                },
                purpose="research.literature-search-artifacts.v1",
                created_at=committed_at,
            )
            self.conn.execute(
                """INSERT INTO template_core_research_literature_searches_v1(
                       request_hash,workspace_id,project_id,task_id,plan_id,
                       run_id,actor_id,results_hash,idempotency_key,
                       artifact_refs_json,receipt_json,committed_at
                   ) VALUES(?,?,?,?,?,?,?,?,?,?,?,?)""",
                (
                    request_hash, refs.workspace_id, refs.project_id,
                    refs.task_id, refs.plan_id, refs.run_id, refs.actor_id,
                    results_hash, idempotency_key, _json(expected_refs),
                    _json(receipt), committed_at,
                ),
            )
            readback = self.conn.execute(
                """SELECT * FROM template_core_research_literature_searches_v1
                   WHERE request_hash=?""",
                (request_hash,),
            ).fetchone()
            if readback is None:
                raise ResearchError(
                    "research.literature_artifact_readback_invalid",
                    "literature Artifact receipt was not persisted",
                )
            return self._read_literature_artifact_receipt(
                refs=refs,
                row=readback,
                request_hash=request_hash,
                results_hash=results_hash,
                idempotency_key=idempotency_key,
                items=safe_items,
                expected_refs=expected_refs,
            )

    def _read_literature_artifact_receipt(
        self,
        *,
        refs: CoreRefs,
        row: sqlite3.Row,
        request_hash: str,
        results_hash: str,
        idempotency_key: str,
        items: Sequence[Mapping[str, Any]],
        expected_refs: Sequence[Mapping[str, str]],
    ) -> Mapping[str, Any]:
        expected_scope = (
            refs.workspace_id, refs.project_id, refs.task_id, refs.plan_id,
            refs.run_id, refs.actor_id, results_hash, idempotency_key,
            _json(list(expected_refs)),
        )
        observed_scope = tuple(row[field] for field in (
            "workspace_id", "project_id", "task_id", "plan_id", "run_id",
            "actor_id", "results_hash", "idempotency_key", "artifact_refs_json",
        ))
        if row["request_hash"] != request_hash or observed_scope != expected_scope:
            raise ResearchError(
                "research.literature_artifact_idempotency_conflict",
                "literature Artifact receipt replay changed its exact binding",
            )
        try:
            artifact_refs = json.loads(row["artifact_refs_json"])
            receipt = json.loads(row["receipt_json"])
        except (TypeError, ValueError, json.JSONDecodeError) as exc:
            raise ResearchError(
                "research.literature_artifact_readback_invalid",
                "literature Artifact receipt is not canonical JSON",
            ) from exc
        if artifact_refs != list(expected_refs) or not isinstance(receipt, Mapping):
            raise ResearchError(
                "research.literature_artifact_readback_invalid",
                "literature Artifact references failed exact readback",
            )
        expected_payload = {
            "workspace_id": refs.workspace_id,
            "project_id": refs.project_id,
            "task_id": refs.task_id,
            "run_id": refs.run_id,
            "request_hash": request_hash,
            "results_hash": results_hash,
            "idempotency_key": idempotency_key,
            "committed": True,
            "artifact_refs": list(expected_refs),
            "committed_at": row["committed_at"],
        }
        payload = receipt.get("payload")
        proof = receipt.get("proof")
        if (
            set(receipt) != {"payload", "proof", "receipt_hash"}
            or not isinstance(payload, Mapping)
            or not isinstance(proof, Mapping)
            or set(payload) != {
                "authority", "audit_id", "issuer_key_id",
                "issuer_key_fingerprint", *expected_payload,
            }
            or set(proof) != {
                "algorithm", "key_id", "key_fingerprint_sha256", "purpose",
                "payload_sha256", "value",
            }
            or payload.get("authority") != "mis_core"
            or any(payload.get(key) != value for key, value in expected_payload.items())
            or proof.get("algorithm") != "ed25519"
            or proof.get("purpose") != "research.literature-search-artifacts.v1"
            or proof.get("key_id") != payload.get("issuer_key_id")
            or proof.get("key_fingerprint_sha256")
            != payload.get("issuer_key_fingerprint")
            or proof.get("payload_sha256") != canonical_hash(payload)
            or receipt.get("receipt_hash")
            != canonical_hash({"payload": dict(payload), "proof": dict(proof)})
        ):
            raise ResearchError(
                "research.literature_artifact_readback_invalid",
                "literature Artifact signed receipt failed exact readback",
            )
        audit = self.conn.execute(
            """SELECT purpose,payload_hash,key_id,created_at
               FROM template_core_receipt_audit_v1 WHERE audit_id=?""",
            (payload.get("audit_id"),),
        ).fetchone()
        if audit is None or tuple(audit) != (
            "research.literature-search-artifacts.v1",
            canonical_hash(payload),
            payload.get("issuer_key_id"),
            row["committed_at"],
        ):
            raise ResearchError(
                "research.literature_artifact_readback_invalid",
                "literature Artifact Audit binding failed exact readback",
            )
        for item, artifact_ref in zip(items, expected_refs, strict=True):
            artifact_id = str(artifact_ref["artifact_id"])
            expected_artifact = _literature_base_artifact(
                refs=refs, artifact_id=artifact_id, item=item,
                committed_at=str(row["committed_at"]),
            )
            artifact = self.conn.execute(
                """SELECT artifact_id,task_id,run_id,artifact_type,title,uri,
                          summary,content_hash,created_at
                   FROM artifacts WHERE artifact_id=?""",
                (artifact_id,),
            ).fetchone()
            if artifact is None or dict(artifact) != expected_artifact:
                raise ResearchError(
                    "research.literature_artifact_readback_invalid",
                    "literature base Artifact failed exact readback",
                )
            expected_authority = _literature_artifact_authority(
                refs=refs, artifact_id=artifact_id, item=item,
            )
            authorities = self.conn.execute(
                """SELECT workspace_id,project_id,payload_json,payload_hash,
                          status,created_at
                   FROM template_core_research_authority_v1
                   WHERE authority_kind='artifact' AND record_id=?""",
                (artifact_id,),
            ).fetchall()
            if len(authorities) != 1:
                raise ResearchError(
                    "research.literature_artifact_readback_invalid",
                    "literature Artifact authority is missing or ambiguous",
                )
            authority = authorities[0]
            if (
                authority["workspace_id"] != refs.workspace_id
                or authority["project_id"] != refs.project_id
                or authority["payload_json"] != _json(expected_authority)
                or authority["payload_hash"] != canonical_hash(expected_authority)
                or authority["status"] != "active"
                or authority["created_at"] != row["committed_at"]
            ):
                raise ResearchError(
                    "research.literature_artifact_readback_invalid",
                    "literature Artifact authority failed exact readback",
                )
        return dict(receipt)

    def read_verified_artifact_text(
        self,
        *,
        refs: CoreRefs,
        artifact_id: str,
        allowed_media_types: frozenset[str],
    ) -> Mapping[str, Any]:
        if (
            not isinstance(allowed_media_types, frozenset)
            or not allowed_media_types
            or not allowed_media_types.issubset(_RESEARCH_ARTIFACT_TEXT_MEDIA_TYPES)
        ):
            raise ValueError("Research Artifact media allowlist is invalid")
        stored = self._read_artifact_content_row(refs=refs, artifact_id=artifact_id)
        if stored is None:
            raise ResearchError(
                "research.artifact_content_missing",
                "verified Research Artifact content is unavailable",
            )
        if stored["media_type"] not in allowed_media_types:
            raise ResearchError(
                "research.artifact_media_type_mismatch",
                "Research Artifact content has an unexpected media type",
            )
        self._require_verified_artifact_metadata(
            refs=refs,
            artifact_id=artifact_id,
            expected_sha256=str(stored["content_sha256"]),
            expected_media_type=str(stored["media_type"]),
        )
        return {
            key: stored[key]
            for key in (
                "artifact_id", "media_type", "text", "content_sha256", "size_bytes"
            )
        }

    def materialize_bdci_package(
        self,
        *,
        refs: CoreRefs,
        request_hash: str,
        package: Mapping[str, Any],
        source_reference_hash: str,
        evidence_chain_hash: str,
        materialized_at: str,
    ) -> Mapping[str, Any]:
        """Materialize one deterministic six-entry package in the caller transaction."""

        if not self.conn.in_transaction:
            raise RuntimeError(
                "Research BDCI materialization requires a caller transaction"
            )
        for value, label in (
            (request_hash, "request_hash"),
            (source_reference_hash, "source_reference_hash"),
            (evidence_chain_hash, "evidence_chain_hash"),
        ):
            _require_lower_sha256(value, label)
        _require_aware_timestamp(materialized_at, "materialized_at")
        if not isinstance(package, Mapping) or set(package) != {
            "package_hash", "manifest", "files",
        }:
            raise ValueError("Research BDCI package must contain exact verified fields")
        manifest = package["manifest"]
        files = package["files"]
        package_hash = str(package["package_hash"])
        if not isinstance(manifest, Mapping) or not isinstance(files, Mapping):
            raise ValueError("Research BDCI manifest and files must be objects")
        manifest_document = dict(manifest)
        if (
            set(manifest_document) != {
                "schema_version", "entries", "required_outputs",
                "core_readback_receipt_hash", "contains_raw_prompts_or_secrets",
                "total_size_bytes",
            }
            or manifest_document.get("schema_version") != "bdci-2026-submission/v1"
            or canonical_hash(manifest_document) != package_hash
        ):
            raise ValueError("Research BDCI manifest hash or schema is invalid")
        if set(files) != set(_BDCI_ENTRY_MEDIA_TYPES):
            raise ValueError("Research BDCI package must contain the exact six entries")
        entries: list[dict[str, Any]] = []
        encoded_files: dict[str, bytes] = {}
        for path in sorted(_BDCI_ENTRY_MEDIA_TYPES):
            content = files[path]
            if not isinstance(content, str) or not content:
                raise ValueError("Research BDCI entry must be non-empty text")
            reject_sensitive_text(content, path=f"bdci.files.{path}")
            encoded = content.encode("utf-8", errors="strict")
            encoded_files[path] = encoded
            entries.append({
                "path": path,
                "sha256": hashlib.sha256(encoded).hexdigest(),
                "size_bytes": len(encoded),
            })
        total_size = sum(entry["size_bytes"] for entry in entries)
        if not 1 <= total_size <= _RESEARCH_BDCI_PACKAGE_LIMIT:
            raise ValueError("Research BDCI package size is out of bounds")
        if manifest_document.get("entries") != entries:
            raise ValueError("Research BDCI manifest does not exactly bind its entries")
        if (
            manifest_document.get("required_outputs") != _BDCI_REQUIRED_OUTPUTS
            or manifest_document.get("contains_raw_prompts_or_secrets") is not False
            or manifest_document.get("core_readback_receipt_hash")
            != evidence_chain_hash
            or isinstance(manifest_document.get("total_size_bytes"), bool)
            or manifest_document.get("total_size_bytes") != total_size
        ):
            raise ValueError(
                "Research BDCI manifest aggregate contract is invalid"
            )
        package_id = "bdci_pkg_" + canonical_hash({
            "request_hash": request_hash,
            "package_hash": package_hash,
            "source_reference_hash": source_reference_hash,
            "evidence_chain_hash": evidence_chain_hash,
        })[:24]
        with self._atomic("research_bdci_package_materialize"):
            existing = self.read_bdci_package(refs=refs, request_hash=request_hash)
            if existing is not None:
                expected = {
                    "package_id": package_id,
                    "workspace_id": refs.workspace_id,
                    "project_id": refs.project_id,
                    "task_id": refs.task_id,
                    "plan_id": refs.plan_id,
                    "run_id": refs.run_id,
                    "package_hash": package_hash,
                    "source_reference_hash": source_reference_hash,
                    "evidence_chain_hash": evidence_chain_hash,
                    "manifest": manifest_document,
                    "files": dict(files),
                    "entries": entries,
                    "entry_count": 6,
                    "total_size_bytes": total_size,
                    "materialized_at": materialized_at,
                }
                if existing != expected:
                    raise ValueError("Research BDCI package is immutable")
                return existing
            self.conn.execute(
                """INSERT INTO template_core_research_bdci_packages_v1(
                       package_id,workspace_id,project_id,task_id,plan_id,run_id,
                       operation_request_hash,schema_version,source_reference_hash,
                       evidence_chain_hash,manifest_json,package_hash,entry_count,
                       total_size_bytes,materialized_at
                   ) VALUES(?,?,?,?,?,? ,?,'bdci-2026-submission/v1',?,?,?,?,6,?,?)""",
                (
                    package_id,
                    refs.workspace_id,
                    refs.project_id,
                    refs.task_id,
                    refs.plan_id,
                    refs.run_id,
                    request_hash,
                    source_reference_hash,
                    evidence_chain_hash,
                    _json(manifest_document),
                    package_hash,
                    total_size,
                    materialized_at,
                ),
            )
            for path, encoded in encoded_files.items():
                self.conn.execute(
                    """INSERT INTO template_core_research_bdci_package_entries_v1(
                           package_id,path,media_type,content_blob,content_sha256,
                           size_bytes,source_artifact_id
                       ) VALUES(?,?,?,?,?,?,NULL)""",
                    (
                        package_id,
                        path,
                        _BDCI_ENTRY_MEDIA_TYPES[path],
                        sqlite3.Binary(encoded),
                        hashlib.sha256(encoded).hexdigest(),
                        len(encoded),
                    ),
                )
            readback = self.read_bdci_package(refs=refs, request_hash=request_hash)
            if readback is None:
                raise ValueError("Research BDCI package exact readback failed")
            return readback

    def read_bdci_package(
        self, *, refs: CoreRefs, request_hash: str,
    ) -> Mapping[str, Any] | None:
        _require_lower_sha256(request_hash, "request_hash")
        row = self.conn.execute(
            """SELECT * FROM template_core_research_bdci_packages_v1
               WHERE workspace_id=? AND project_id=? AND task_id=? AND plan_id=?
                 AND run_id=? AND operation_request_hash=?""",
            (
                refs.workspace_id, refs.project_id, refs.task_id, refs.plan_id,
                refs.run_id, request_hash,
            ),
        ).fetchone()
        if row is None:
            return None
        package_row = dict(row)
        try:
            manifest = json.loads(package_row["manifest_json"])
        except (TypeError, ValueError) as exc:
            raise ValueError("Research BDCI manifest storage is invalid") from exc
        if (
            not isinstance(manifest, Mapping)
            or manifest.get("schema_version") != package_row["schema_version"]
            or canonical_hash(manifest) != package_row["package_hash"]
        ):
            raise ValueError("Research BDCI manifest failed exact hash readback")
        rows = self.conn.execute(
            """SELECT path,media_type,content_blob,content_sha256,size_bytes,
                      source_artifact_id
               FROM template_core_research_bdci_package_entries_v1
               WHERE package_id=? ORDER BY path""",
            (package_row["package_id"],),
        ).fetchall()
        if len(rows) != 6 or {str(item["path"]) for item in rows} != set(
            _BDCI_ENTRY_MEDIA_TYPES
        ):
            raise ValueError("Research BDCI package entry set is invalid")
        files: dict[str, str] = {}
        entries: list[dict[str, Any]] = []
        total_size = 0
        for entry in rows:
            path = str(entry["path"])
            content = bytes(entry["content_blob"])
            if (
                entry["media_type"] != _BDCI_ENTRY_MEDIA_TYPES[path]
                or entry["source_artifact_id"] is not None
                or len(content) != int(entry["size_bytes"])
                or hashlib.sha256(content).hexdigest() != entry["content_sha256"]
            ):
                raise ValueError("Research BDCI entry failed exact hash readback")
            try:
                files[path] = content.decode("utf-8", errors="strict")
            except UnicodeDecodeError as exc:
                raise ValueError("Research BDCI entry is not strict UTF-8") from exc
            entries.append({
                "path": path,
                "sha256": entry["content_sha256"],
                "size_bytes": int(entry["size_bytes"]),
            })
            total_size += int(entry["size_bytes"])
        if (
            manifest.get("entries") != entries
            or set(manifest) != {
                "schema_version", "entries", "required_outputs",
                "core_readback_receipt_hash", "contains_raw_prompts_or_secrets",
                "total_size_bytes",
            }
            or manifest.get("required_outputs") != _BDCI_REQUIRED_OUTPUTS
            or manifest.get("contains_raw_prompts_or_secrets") is not False
            or manifest.get("core_readback_receipt_hash")
            != package_row["evidence_chain_hash"]
            or isinstance(manifest.get("total_size_bytes"), bool)
            or manifest.get("total_size_bytes") != total_size
            or int(package_row["entry_count"]) != 6
            or int(package_row["total_size_bytes"]) != total_size
            or total_size > _RESEARCH_BDCI_PACKAGE_LIMIT
        ):
            raise ValueError("Research BDCI package aggregate readback is invalid")
        return {
            "package_id": package_row["package_id"],
            "workspace_id": package_row["workspace_id"],
            "project_id": package_row["project_id"],
            "task_id": package_row["task_id"],
            "plan_id": package_row["plan_id"],
            "run_id": package_row["run_id"],
            "package_hash": package_row["package_hash"],
            "source_reference_hash": package_row["source_reference_hash"],
            "evidence_chain_hash": package_row["evidence_chain_hash"],
            "manifest": dict(manifest),
            "files": files,
            "entries": entries,
            "entry_count": 6,
            "total_size_bytes": total_size,
            "materialized_at": package_row["materialized_at"],
        }

    def _read_artifact_content_row(
        self, *, refs: CoreRefs, artifact_id: str,
    ) -> dict[str, Any] | None:
        row = self.conn.execute(
            """SELECT * FROM template_core_research_artifact_content_v1
               WHERE workspace_id=? AND project_id=? AND task_id=? AND run_id=?
                 AND artifact_id=?""",
            (
                refs.workspace_id, refs.project_id, refs.task_id, refs.run_id,
                artifact_id,
            ),
        ).fetchone()
        if row is None:
            return None
        value = dict(row)
        content = bytes(value.pop("content_blob"))
        if (
            value["encoding"] != "utf-8"
            or not 1 <= int(value["size_bytes"]) <= _RESEARCH_ARTIFACT_CONTENT_LIMIT
            or int(value["size_bytes"]) != len(content)
            or hashlib.sha256(content).hexdigest() != value["content_sha256"]
        ):
            raise ValueError("Research Artifact content failed exact hash readback")
        try:
            text = content.decode("utf-8", errors="strict")
        except UnicodeDecodeError as exc:
            raise ValueError("Research Artifact content is not strict UTF-8") from exc
        if "\x00" in text:
            raise ValueError("Research Artifact content contains a NUL character")
        reject_sensitive_text(text, path="research_artifact.content")
        return {**value, "text": text}

    def _require_verified_artifact_metadata(
        self,
        *,
        refs: CoreRefs,
        artifact_id: str,
        expected_sha256: str,
        expected_media_type: str,
    ) -> Mapping[str, Any]:
        row = self.conn.execute(
            """SELECT payload_json,payload_hash,created_at
               FROM template_core_research_authority_v1
               WHERE workspace_id=? AND project_id=? AND authority_kind='artifact'
                 AND record_id=? AND status='active'""",
            (refs.workspace_id, refs.project_id, artifact_id),
        ).fetchone()
        if row is None:
            raise ResearchError(
                "research.artifact_core_readback_invalid",
                "Research Artifact has no active Core authority metadata",
            )
        try:
            authority = json.loads(row["payload_json"])
        except (TypeError, ValueError) as exc:
            raise ValueError("Research Artifact authority metadata is invalid") from exc
        if (
            not isinstance(authority, Mapping)
            or set(authority) != {
                "workspace_id", "project_id", "task_id", "run_id",
                "artifact_id", "sha256", "sha256_verified", "media_type",
            }
            or row["payload_json"] != _json(authority)
            or canonical_hash(authority) != row["payload_hash"]
            or authority.get("workspace_id") != refs.workspace_id
            or authority.get("project_id") != refs.project_id
            or authority.get("task_id") != refs.task_id
            or authority.get("run_id") != refs.run_id
            or authority.get("artifact_id") != artifact_id
            or authority.get("sha256_verified") is not True
            or authority.get("sha256") != expected_sha256
            or authority.get("media_type") != expected_media_type
        ):
            raise ResearchError(
                "research.artifact_core_readback_invalid",
                "Research Artifact authority metadata does not exactly bind its content",
            )
        try:
            artifact = self.conn.execute(
                """SELECT task_id,run_id,content_hash,created_at FROM artifacts
                   WHERE artifact_id=?""",
                (artifact_id,),
            ).fetchone()
        except sqlite3.OperationalError as exc:
            raise ResearchError(
                "research.artifact_metadata_unavailable",
                "Core Artifact metadata storage is unavailable",
            ) from exc
        if (
            artifact is None
            or artifact["task_id"] != refs.task_id
            or artifact["run_id"] != refs.run_id
            or artifact["content_hash"] != expected_sha256
            or artifact["created_at"] != row["created_at"]
        ):
            raise ResearchError(
                "research.artifact_core_readback_invalid",
                "Core Artifact metadata does not exactly bind the verified content",
            )
        return dict(authority)

    def read_runtime_output(
        self,
        *,
        output_ref: str,
        workspace_id: str,
        project_id: str,
        run_id: str,
    ) -> Mapping[str, Any]:
        """Read and validate the exact JSON bytes produced by a runtime.

        Scope and role/schema authority are derived from the persisted runtime
        request, Run, Agent Plan and Core attestation.  The caller supplies
        only narrowing bindings; it cannot nominate a Task, Plan, Agent or
        schema for the Artifact.
        """

        try:
            artifact_id = _runtime_output_artifact_id(output_ref)
            with _transaction_scope(
                self.conn, "research_runtime_output_readback", immediate=False,
            ):
                candidates = self.conn.execute(
                    """SELECT r.runtime_request_id
                       FROM template_runtime_receipts_v1 r
                       JOIN template_runtime_requests_v1 q
                         ON q.runtime_request_id=r.runtime_request_id
                       WHERE r.output_ref=? AND r.state='completed'
                         AND q.workspace_id=? AND q.project_id=? AND q.run_id=?
                       ORDER BY r.runtime_request_id,r.revision""",
                    (output_ref, workspace_id, project_id, run_id),
                ).fetchall()
                request_ids = {str(row["runtime_request_id"]) for row in candidates}
                if len(request_ids) != 1:
                    raise ValueError("runtime output reference is missing or ambiguous")
                return self._load_runtime_output_locked(
                    runtime_request_id=next(iter(request_ids)),
                    output_ref=output_ref,
                    expected_workspace_id=workspace_id,
                    expected_project_id=project_id,
                    expected_run_id=run_id,
                    expected_artifact_id=artifact_id,
                )
        except ResearchError:
            raise
        except Exception as exc:
            raise ResearchError(
                "research.runtime_output_readback_invalid",
                "MIS Core could not verify the governed runtime output Artifact",
            ) from exc

    def commit_runtime_domain_output_and_event(
        self,
        *,
        request: Any,
        role: str,
        output: Mapping[str, Any],
        runtime_receipt_hash: str,
        idempotency_key: str,
    ) -> Mapping[str, Any]:
        """Atomically finalize one attested completed runtime output.

        The supplied output is only a locator.  All authoritative request,
        receipt, role/schema, Artifact and Core-reference data is read again
        under one SQLite writer transaction before the standard domain record
        and outbox event are appended.
        """

        failure_code = "research.runtime_output_commit_invalid"
        try:
            request_document = _runtime_request_document(request)
            expected_key = _runtime_output_idempotency_key(
                request_document["runtime_request_id"], runtime_receipt_hash,
            )
            if idempotency_key != expected_key:
                raise ValueError("runtime output idempotency key is not Core-derived")
            if not isinstance(output, Mapping):
                raise TypeError("runtime output locator must be a mapping")
            output_ref = str(output.get("output_ref") or "")
            artifact_id = _runtime_output_artifact_id(output_ref)
            if output.get("artifact_id") != artifact_id:
                raise ValueError("runtime output locator changed its Artifact id")

            with _transaction_scope(
                self.conn, "research_runtime_output_commit", immediate=True,
            ):
                # Upgrade a caller-owned deferred transaction before any
                # authority read.  A competing writer therefore fails closed
                # instead of creating a read/commit TOCTOU window.
                self.conn.execute(
                    """UPDATE template_core_research_runtime_output_commits_v1
                       SET idempotency_key=idempotency_key WHERE 0"""
                )
                loaded = self._load_runtime_output_locked(
                    runtime_request_id=request_document["runtime_request_id"],
                    output_ref=output_ref,
                    expected_workspace_id=request_document["workspace_id"],
                    expected_project_id=request_document["project_id"],
                    expected_run_id=request_document["run_id"],
                    expected_artifact_id=artifact_id,
                    expected_role=role,
                    expected_runtime_receipt_hash=runtime_receipt_hash,
                    expected_request_document=request_document,
                )
                existing = self.conn.execute(
                    """SELECT *
                       FROM template_core_research_runtime_output_commits_v1
                       WHERE idempotency_key=?""",
                    (expected_key,),
                ).fetchone()
                if existing is not None:
                    return self._verify_runtime_output_commit_row(existing, loaded)

                committed_at = str(loaded["runtime_receipt_created_at"])
                digest = canonical_hash({
                    "runtime_request_id": request_document["runtime_request_id"],
                    "runtime_receipt_hash": runtime_receipt_hash,
                })
                event_id = f"evt_research_runtime_output_{digest}"
                domain_value = self._runtime_output_domain_value(
                    loaded=loaded, idempotency_key=expected_key,
                    committed_at=committed_at,
                )
                event = self._runtime_output_event(
                    loaded=loaded, event_id=event_id, committed_at=committed_at,
                )
                dispatch = self.conn.execute(
                    """SELECT authorization_receipt_hash
                       FROM template_core_research_runtime_dispatch_authorizations_v1
                       WHERE runtime_request_id=?""",
                    (loaded["runtime_request_id"],),
                ).fetchone()
                children = self.transact_domain_records_and_events(
                    namespace="research_lab",
                    workspace_id=loaded["workspace_id"],
                    operations=({
                        "kind": "runtime_output",
                        "record_id": loaded["artifact_id"],
                        "expected_version": 0,
                        "value": domain_value,
                    },),
                    events=(event,),
                    runtime_dispatch_authority=(
                        None if dispatch is None else {
                            "runtime_request_id": loaded["runtime_request_id"],
                            "runtime_receipt_hash": loaded[
                                "runtime_receipt_hash"
                            ],
                            "authorization_receipt_hash": dispatch[
                                "authorization_receipt_hash"
                            ],
                        }
                    ),
                )
                if len(children["records"]) != 1 or len(children["events"]) != 1:
                    raise ValueError("runtime output child transaction is incomplete")
                domain_receipt = dict(children["records"][0])
                outbox_receipt = dict(children["events"][0])
                domain_row, history_row, outbox_row = self._read_runtime_output_children(
                    loaded=loaded, event=event,
                )
                self._verify_exact_core_receipt(
                    domain_receipt,
                    purpose="research.domain-record-commit.v1",
                    bindings={
                        "namespace": "research_lab",
                        "workspace_id": loaded["workspace_id"],
                        "project_id": loaded["project_id"],
                        "kind": "runtime_output",
                        "record_id": loaded["artifact_id"],
                        "value_hash": domain_row["value_hash"],
                        "value": domain_value,
                        "version": 1,
                        "history_anchor_type": "genesis",
                        "previous_history_hash": "genesis",
                        "history_hash": history_row["history_hash"],
                        "committed": True,
                    },
                    created_at=committed_at,
                    failure_code=failure_code,
                )
                self._verify_exact_core_receipt(
                    outbox_receipt,
                    purpose="research.outbox-event-commit.v1",
                    bindings={
                        "event_id": event_id,
                        "event_hash": outbox_row["event_hash"],
                        "committed": True,
                    },
                    created_at=committed_at,
                    failure_code=failure_code,
                )
                aggregate_payload = self._runtime_output_commit_payload(
                    loaded=loaded,
                    idempotency_key=expected_key,
                    domain_value_hash=str(domain_row["value_hash"]),
                    domain_history_hash=str(history_row["history_hash"]),
                    domain_receipt_hash=str(domain_receipt["receipt_hash"]),
                    event_id=event_id,
                    event_hash=str(outbox_row["event_hash"]),
                    outbox_receipt_hash=str(outbox_receipt["receipt_hash"]),
                    committed_at=committed_at,
                )
                aggregate = self.issuer.issue_audited(
                    self.conn,
                    aggregate_payload,
                    purpose=receipt_purpose("research.runtime-output-commit/v1"),
                    created_at=committed_at,
                )
                self._verify_exact_core_receipt(
                    aggregate,
                    purpose="research.runtime-output-commit/v1",
                    bindings=aggregate_payload,
                    created_at=committed_at,
                    failure_code=failure_code,
                )
                self.conn.execute(
                    """INSERT INTO template_core_research_runtime_output_commits_v1(
                           idempotency_key,runtime_request_id,runtime_receipt_id,
                           runtime_receipt_hash,workspace_id,project_id,task_id,
                           plan_id,run_id,agent_id,role,output_ref,artifact_id,
                           media_type,content_sha256,size_bytes,
                           output_schema_version,output_schema_hash,
                           structured_output_hash,domain_kind,domain_record_id,
                           domain_version,domain_value_hash,domain_history_hash,
                           domain_receipt_hash,domain_receipt_json,event_id,event_hash,
                           outbox_receipt_hash,outbox_receipt_json,
                           commit_receipt_hash,receipt_json,committed_at
                       ) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
                    (
                        expected_key, loaded["runtime_request_id"],
                        loaded["runtime_receipt_id"], loaded["runtime_receipt_hash"],
                        loaded["workspace_id"], loaded["project_id"],
                        loaded["task_id"], loaded["plan_id"], loaded["run_id"],
                        loaded["agent_id"], loaded["role"], loaded["output_ref"],
                        loaded["artifact_id"], loaded["media_type"], loaded["sha256"],
                        loaded["size_bytes"], loaded["output_schema"],
                        loaded["output_schema_hash"], loaded["structured_output_hash"],
                        "runtime_output", loaded["artifact_id"], 1,
                        domain_row["value_hash"], history_row["history_hash"],
                        domain_receipt["receipt_hash"], _json(domain_receipt),
                        event_id, outbox_row["event_hash"],
                        outbox_receipt["receipt_hash"], _json(outbox_receipt),
                        aggregate["receipt_hash"], _json(aggregate), committed_at,
                    ),
                )
                persisted = self.conn.execute(
                    """SELECT *
                       FROM template_core_research_runtime_output_commits_v1
                       WHERE idempotency_key=?""",
                    (expected_key,),
                ).fetchone()
                if persisted is None:
                    raise ValueError("runtime output aggregate readback is missing")
                return self._verify_runtime_output_commit_row(persisted, loaded)
        except ResearchError:
            raise
        except Exception as exc:
            raise ResearchError(
                failure_code,
                "MIS Core could not atomically commit the governed runtime output",
            ) from exc

    def _load_runtime_output_locked(
        self,
        *,
        runtime_request_id: str,
        output_ref: str,
        expected_workspace_id: str,
        expected_project_id: str,
        expected_run_id: str,
        expected_artifact_id: str,
        expected_role: str | None = None,
        expected_runtime_receipt_hash: str | None = None,
        expected_request_document: Mapping[str, Any] | None = None,
    ) -> dict[str, Any]:
        request_row = self.conn.execute(
            "SELECT * FROM template_runtime_requests_v1 WHERE runtime_request_id=?",
            (runtime_request_id,),
        ).fetchone()
        if request_row is None:
            raise ValueError("runtime request readback is missing")
        request_document = _runtime_request_document_from_row(request_row)
        request_hash = _runtime_request_hash_from_row(request_row)
        if (
            request_row["request_hash"] != request_hash
            or request_document["template_id"] != "research_lab"
            or request_document["workspace_id"] != expected_workspace_id
            or request_document["project_id"] != expected_project_id
            or request_document["run_id"] != expected_run_id
            or (
                expected_request_document is not None
                and request_document != _canonical_json_object(expected_request_document)
            )
        ):
            raise ValueError("runtime request scope or hash binding changed")
        receipt_rows = self.conn.execute(
            """SELECT * FROM template_runtime_receipts_v1
               WHERE runtime_request_id=? ORDER BY revision""",
            (runtime_request_id,),
        ).fetchall()
        previous_hash: str | None = None
        receipts: list[dict[str, Any]] = []
        for revision, row in enumerate(receipt_rows, 1):
            document = _runtime_receipt_document_from_row(row)
            if (
                int(row["revision"]) != revision
                or row["request_hash"] != request_hash
                or row["previous_receipt_hash"] != previous_hash
                or row["receipt_hash"] != _runtime_receipt_hash_from_row(row, document)
            ):
                raise ValueError("runtime receipt chain readback changed")
            receipts.append(document)
            previous_hash = str(row["receipt_hash"])
        if not receipts:
            raise ValueError("runtime receipt chain is empty")
        receipt = receipts[-1]
        if (
            receipt["state"] != "completed"
            or receipt["output_ref"] != output_ref
            or receipt["provider"] != request_document["provider"]
            or receipt["model"] != request_document["model"]
            or receipt["output_schema_version"]
            != request_document["expected_output_schema_version"]
            or receipt["expected_output_schema"]
            != request_document["expected_output_schema"]
            or (
                expected_runtime_receipt_hash is not None
                and receipt["receipt_hash"] != expected_runtime_receipt_hash
            )
        ):
            raise ValueError("latest runtime receipt is not the exact completed output")

        attestation = self.conn.execute(
            """SELECT * FROM template_core_research_runtime_attestations_v1
               WHERE runtime_receipt_id=?""",
            (receipt["runtime_receipt_id"],),
        ).fetchone()
        if attestation is None:
            raise ValueError("runtime receipt has no Core attestation")
        role = str(attestation["role"])
        if expected_role is not None and role != expected_role:
            raise ValueError("runtime output role binding changed")
        from templates.research_lab.runtime_team import (
            DEFAULT_TEAM,
            RESEARCH_OUTPUT_SCHEMAS,
        )
        steps = [step for step in DEFAULT_TEAM if step.role == role]
        if len(steps) != 1:
            raise ValueError("runtime output role is not frozen")
        schema_version = steps[0].output_schema
        schema = RESEARCH_OUTPUT_SCHEMAS.get(schema_version)
        if (
            schema is None
            or schema_version != request_document["expected_output_schema_version"]
            or _canonical_json_object(schema)
            != request_document["expected_output_schema"]
        ):
            raise ValueError("runtime output frozen schema binding changed")
        lifecycle_payload = {
            "runtime_receipt_id": receipt["runtime_receipt_id"],
            "runtime_request_id": runtime_request_id,
            "workspace_id": request_document["workspace_id"],
            "project_id": request_document["project_id"],
            "template_id": "research_lab",
            "profile_id": request_document["profile_id"],
            "run_id": request_document["run_id"],
            "agent_id": request_document["agent_id"],
            "team_id": request_document["team_id"],
            "role": role,
            "request_hash": request_hash,
            "runtime_receipt_hash": receipt["receipt_hash"],
            "runtime_receipt_document_hash": canonical_hash(receipt),
            "policy_hash": request_document["policy_hash"],
            "input_ref": request_document["input_ref"],
            "provider": request_document["provider"],
            "model": request_document["model"],
            "output_schema_version": schema_version,
            "expected_output_schema_hash": canonical_hash(schema),
            "attested_at": receipt["created_at"],
            "verified": True,
        }
        self._verify_runtime_attestation_row(attestation, lifecycle_payload)
        binding = self._load_runtime_output_artifact_binding_locked(
            request_document=request_document,
            request_hash=request_hash,
            receipt=receipt,
            role=role,
            schema_version=schema_version,
            schema=schema,
        )
        output_attestation = self.conn.execute(
            """SELECT * FROM template_core_research_runtime_output_attestations_v1
               WHERE runtime_receipt_id=?""",
            (receipt["runtime_receipt_id"],),
        ).fetchone()
        if output_attestation is None:
            raise ValueError("completed runtime output has no signed attestation")
        self._verify_runtime_output_attestation_locked(output_attestation, binding)
        return {
            "runtime_request_id": runtime_request_id,
            "runtime_receipt_id": receipt["runtime_receipt_id"],
            "runtime_receipt_hash": receipt["receipt_hash"],
            "runtime_receipt_created_at": receipt["created_at"],
            "workspace_id": binding["workspace_id"],
            "project_id": binding["project_id"],
            "task_id": binding["task_id"],
            "plan_id": binding["plan_id"],
            "run_id": binding["run_id"],
            "agent_id": binding["agent_id"],
            "role": role,
            "output_ref": output_ref,
            "artifact_id": expected_artifact_id,
            "media_type": binding["media_type"],
            "sha256": binding["content_sha256"],
            "size_bytes": binding["size_bytes"],
            "sha256_verified": True,
            "output_schema": schema_version,
            "output_schema_hash": binding["output_schema_hash"],
            "structured_output": json.loads(
                self._read_artifact_content_row(
                    refs=CoreRefs(
                        binding["workspace_id"], binding["project_id"],
                        binding["task_id"], binding["plan_id"],
                        binding["run_id"], binding["agent_id"],
                    ),
                    artifact_id=expected_artifact_id,
                )["text"]
            ),
            "structured_output_hash": binding["structured_output_hash"],
            "output_attestation_receipt_hash": output_attestation[
                "attestation_receipt_hash"
            ],
        }

    def _runtime_output_commit_payload(
        self,
        *,
        loaded: Mapping[str, Any],
        idempotency_key: str,
        domain_value_hash: str,
        domain_history_hash: str,
        domain_receipt_hash: str,
        event_id: str,
        event_hash: str,
        outbox_receipt_hash: str,
        committed_at: str,
    ) -> dict[str, Any]:
        return {
            "idempotency_key": idempotency_key,
            "runtime_request_id": loaded["runtime_request_id"],
            "runtime_receipt_id": loaded["runtime_receipt_id"],
            "runtime_receipt_hash": loaded["runtime_receipt_hash"],
            "output_attestation_receipt_hash": loaded[
                "output_attestation_receipt_hash"
            ],
            "workspace_id": loaded["workspace_id"],
            "project_id": loaded["project_id"],
            "task_id": loaded["task_id"],
            "plan_id": loaded["plan_id"],
            "run_id": loaded["run_id"],
            "agent_id": loaded["agent_id"],
            "role": loaded["role"],
            "output_ref": loaded["output_ref"],
            "artifact_id": loaded["artifact_id"],
            "media_type": loaded["media_type"],
            "content_sha256": loaded["sha256"],
            "size_bytes": loaded["size_bytes"],
            "output_schema_version": loaded["output_schema"],
            "output_schema_hash": loaded["output_schema_hash"],
            "structured_output_hash": loaded["structured_output_hash"],
            "domain_kind": "runtime_output",
            "domain_record_id": loaded["artifact_id"],
            "domain_version": 1,
            "domain_value_hash": domain_value_hash,
            "domain_history_hash": domain_history_hash,
            "domain_receipt_hash": domain_receipt_hash,
            "event_id": event_id,
            "event_hash": event_hash,
            "outbox_receipt_hash": outbox_receipt_hash,
            "committed_at": committed_at,
            "committed": True,
        }

    def _runtime_output_domain_value(
        self, *, loaded: Mapping[str, Any], idempotency_key: str, committed_at: str,
    ) -> dict[str, Any]:
        return {
            "schema_version": "research-runtime-output-record/v1",
            "workspace_id": loaded["workspace_id"],
            "project_id": loaded["project_id"],
            "task_id": loaded["task_id"],
            "plan_id": loaded["plan_id"],
            "run_id": loaded["run_id"],
            "agent_id": loaded["agent_id"],
            "role": loaded["role"],
            "runtime_request_id": loaded["runtime_request_id"],
            "runtime_receipt_id": loaded["runtime_receipt_id"],
            "runtime_receipt_hash": loaded["runtime_receipt_hash"],
            "output_attestation_receipt_hash": loaded[
                "output_attestation_receipt_hash"
            ],
            "output_ref": loaded["output_ref"],
            "artifact_id": loaded["artifact_id"],
            "media_type": loaded["media_type"],
            "content_sha256": loaded["sha256"],
            "size_bytes": loaded["size_bytes"],
            "output_schema_version": loaded["output_schema"],
            "output_schema_hash": loaded["output_schema_hash"],
            "structured_output_hash": loaded["structured_output_hash"],
            "idempotency_key": idempotency_key,
            "created_at": committed_at,
        }

    def _runtime_output_event(
        self, *, loaded: Mapping[str, Any], event_id: str, committed_at: str,
    ) -> dict[str, Any]:
        return {
            "event_id": event_id,
            "event_type": "research.runtime.output.committed",
            "schema_version": "research-runtime-output-event/v1",
            "workspace_id": loaded["workspace_id"],
            "project_id": loaded["project_id"],
            "template_id": "research_lab",
            "task_id": loaded["task_id"],
            "plan_id": loaded["plan_id"],
            "run_id": loaded["run_id"],
            "agent_id": loaded["agent_id"],
            "runtime_request_id": loaded["runtime_request_id"],
            "runtime_receipt_hash": loaded["runtime_receipt_hash"],
            "output_attestation_receipt_hash": loaded[
                "output_attestation_receipt_hash"
            ],
            "output_ref": loaded["output_ref"],
            "artifact_id": loaded["artifact_id"],
            "content_sha256": loaded["sha256"],
            "structured_output_hash": loaded["structured_output_hash"],
            "occurred_at": committed_at,
        }

    def _read_runtime_output_children(
        self, *, loaded: Mapping[str, Any], event: Mapping[str, Any],
    ) -> tuple[sqlite3.Row, sqlite3.Row, sqlite3.Row]:
        expected_idempotency_key = _runtime_output_idempotency_key(
            loaded["runtime_request_id"], loaded["runtime_receipt_hash"],
        )
        domain = self.conn.execute(
            """SELECT * FROM template_domain_records_v1
               WHERE workspace_id=? AND project_id=? AND namespace='research_lab'
                 AND kind='runtime_output' AND record_id=?""",
            (loaded["workspace_id"], loaded["project_id"], loaded["artifact_id"]),
        ).fetchone()
        history = self.conn.execute(
            """SELECT * FROM template_domain_record_history_v1
               WHERE workspace_id=? AND project_id=? AND namespace='research_lab'
                 AND kind='runtime_output' AND record_id=? AND version=1""",
            (loaded["workspace_id"], loaded["project_id"], loaded["artifact_id"]),
        ).fetchone()
        outbox = self.conn.execute(
            "SELECT * FROM template_domain_outbox_v1 WHERE event_id=?",
            (event["event_id"],),
        ).fetchone()
        idempotency = self.conn.execute(
            """SELECT value_hash,version,receipt_json
               FROM template_domain_record_idempotency_v1
               WHERE workspace_id=? AND project_id=? AND namespace='research_lab'
                 AND kind='runtime_output' AND record_id=? AND idempotency_key=?""",
            (
                loaded["workspace_id"], loaded["project_id"],
                loaded["artifact_id"],
                expected_idempotency_key,
            ),
        ).fetchone()
        if domain is None or history is None or outbox is None or idempotency is None:
            raise ValueError("runtime output domain/outbox readback is incomplete")
        value = json.loads(domain["value_json"])
        history_value = json.loads(history["value_json"])
        history_document = {
            "workspace_id": loaded["workspace_id"],
            "project_id": loaded["project_id"],
            "namespace": "research_lab",
            "kind": "runtime_output",
            "record_id": loaded["artifact_id"],
            "version": 1,
            "anchor_type": "genesis",
            "value_json": domain["value_json"],
            "value_hash": domain["value_hash"],
            "previous_history_hash": "genesis",
            "updated_at": domain["updated_at"],
        }
        if (
            int(domain["version"]) != 1
            or canonical_hash(value) != domain["value_hash"]
            or domain["idempotency_key"] != expected_idempotency_key
            or history_value != value
            or history["value_hash"] != domain["value_hash"]
            or history["anchor_type"] != "genesis"
            or history["previous_history_hash"] != "genesis"
            or history["history_hash"] != canonical_hash(history_document)
            or history["updated_at"] != domain["updated_at"]
            or idempotency["value_hash"] != domain["value_hash"]
            or int(idempotency["version"]) != 1
            or idempotency["receipt_json"] != history["receipt_json"]
            or outbox["workspace_id"] != loaded["workspace_id"]
            or outbox["project_id"] != loaded["project_id"]
            or outbox["namespace"] != "research_lab"
            or outbox["created_at"] != event["occurred_at"]
            or outbox["event_json"] != _json(event)
            or outbox["event_hash"] != canonical_hash(event)
        ):
            raise ValueError("runtime output domain/outbox readback changed")
        return domain, history, outbox

    def _verify_runtime_output_commit_row(
        self, row: sqlite3.Row, loaded: Mapping[str, Any],
    ) -> Mapping[str, Any]:
        expected_key = _runtime_output_idempotency_key(
            str(loaded["runtime_request_id"]), str(loaded["runtime_receipt_hash"]),
        )
        digest = canonical_hash({
            "runtime_request_id": loaded["runtime_request_id"],
            "runtime_receipt_hash": loaded["runtime_receipt_hash"],
        })
        event_id = f"evt_research_runtime_output_{digest}"
        event = self._runtime_output_event(
            loaded=loaded, event_id=event_id,
            committed_at=str(loaded["runtime_receipt_created_at"]),
        )
        domain, history, outbox = self._read_runtime_output_children(
            loaded=loaded, event=event,
        )
        column_bindings = {
            "idempotency_key": expected_key,
            "runtime_request_id": loaded["runtime_request_id"],
            "runtime_receipt_id": loaded["runtime_receipt_id"],
            "runtime_receipt_hash": loaded["runtime_receipt_hash"],
            "output_attestation_receipt_hash": loaded[
                "output_attestation_receipt_hash"
            ],
            "workspace_id": loaded["workspace_id"],
            "project_id": loaded["project_id"],
            "task_id": loaded["task_id"],
            "plan_id": loaded["plan_id"],
            "run_id": loaded["run_id"],
            "agent_id": loaded["agent_id"],
            "role": loaded["role"],
            "output_ref": loaded["output_ref"],
            "artifact_id": loaded["artifact_id"],
            "media_type": loaded["media_type"],
            "content_sha256": loaded["sha256"],
            "size_bytes": loaded["size_bytes"],
            "output_schema_version": loaded["output_schema"],
            "output_schema_hash": loaded["output_schema_hash"],
            "structured_output_hash": loaded["structured_output_hash"],
            "domain_kind": "runtime_output",
            "domain_record_id": loaded["artifact_id"],
            "domain_version": 1,
            "domain_value_hash": domain["value_hash"],
            "domain_history_hash": history["history_hash"],
            "domain_receipt_hash": row["domain_receipt_hash"],
            "event_id": event_id,
            "event_hash": outbox["event_hash"],
            "outbox_receipt_hash": row["outbox_receipt_hash"],
            "committed_at": row["committed_at"],
            "committed": True,
        }
        ledger_bindings = {
            key: (
                loaded["output_attestation_receipt_hash"]
                if key == "output_attestation_receipt_hash"
                else row[key]
            )
            for key in column_bindings if key != "committed"
        }
        if (
            any(ledger_bindings[key] != value for key, value in column_bindings.items() if key != "committed")
            or row["committed_at"] != loaded["runtime_receipt_created_at"]
            or row["domain_receipt_json"] != _json(json.loads(row["domain_receipt_json"]))
            or row["outbox_receipt_json"] != _json(json.loads(row["outbox_receipt_json"]))
            or row["receipt_json"] != _json(json.loads(row["receipt_json"]))
        ):
            raise ValueError("runtime output aggregate ledger binding changed")
        domain_receipt = json.loads(row["domain_receipt_json"])
        outbox_receipt = json.loads(row["outbox_receipt_json"])
        aggregate = json.loads(row["receipt_json"])
        domain_value = self._runtime_output_domain_value(
            loaded=loaded, idempotency_key=expected_key,
            committed_at=str(loaded["runtime_receipt_created_at"]),
        )
        if domain["value_json"] != _json(domain_value):
            raise ValueError("runtime output domain value changed from its derivation")
        self._verify_exact_core_receipt(
            domain_receipt,
            purpose="research.domain-record-commit.v1",
            bindings={
                "namespace": "research_lab",
                "workspace_id": loaded["workspace_id"],
                "project_id": loaded["project_id"],
                "kind": "runtime_output",
                "record_id": loaded["artifact_id"],
                "value_hash": domain["value_hash"],
                "value": domain_value,
                "version": 1,
                "history_anchor_type": "genesis",
                "previous_history_hash": "genesis",
                "history_hash": history["history_hash"],
                "committed": True,
            },
            created_at=row["committed_at"],
            failure_code="research.runtime_output_commit_invalid",
        )
        self._verify_exact_core_receipt(
            outbox_receipt,
            purpose="research.outbox-event-commit.v1",
            bindings={
                "event_id": event_id,
                "event_hash": outbox["event_hash"],
                "committed": True,
            },
            created_at=row["committed_at"],
            failure_code="research.runtime_output_commit_invalid",
        )
        self._verify_exact_core_receipt(
            aggregate,
            purpose="research.runtime-output-commit/v1",
            bindings=column_bindings,
            created_at=row["committed_at"],
            failure_code="research.runtime_output_commit_invalid",
        )
        if (
            row["domain_receipt_hash"] != domain_receipt.get("receipt_hash")
            or row["outbox_receipt_hash"] != outbox_receipt.get("receipt_hash")
            or row["commit_receipt_hash"] != aggregate.get("receipt_hash")
            or history["receipt_json"] != row["domain_receipt_json"]
            or history["audit_id"]
            != domain_receipt.get("payload", {}).get("audit_id")
        ):
            raise ValueError("runtime output child or aggregate receipt binding changed")
        return aggregate

    def _verify_exact_core_receipt(
        self,
        envelope: Mapping[str, Any],
        *,
        purpose: str,
        bindings: Mapping[str, Any],
        created_at: str,
        failure_code: str,
    ) -> Mapping[str, Any]:
        if self.receipt_verifier is None:
            raise ResearchError(failure_code, "Core receipt verifier is unavailable")
        normalized_purpose = receipt_purpose(purpose)
        payload = envelope.get("payload") if isinstance(envelope, Mapping) else None
        proof = envelope.get("proof") if isinstance(envelope, Mapping) else None
        payload_keys = set(bindings) | {
            "authority", "audit_id", "issuer_key_id", "issuer_key_fingerprint",
        }
        proof_keys = {
            "algorithm", "key_id", "key_fingerprint_sha256", "purpose",
            "payload_sha256", "value",
        }
        if (
            not isinstance(payload, Mapping)
            or not isinstance(proof, Mapping)
            or set(envelope) != {"payload", "proof", "receipt_hash"}
            or set(payload) != payload_keys
            or set(proof) != proof_keys
            or any(payload.get(key) != value for key, value in bindings.items())
            or payload.get("authority") != "mis_core"
            or proof.get("algorithm") != "ed25519"
            or proof.get("purpose") != normalized_purpose
            or proof.get("key_id") != payload.get("issuer_key_id")
            or proof.get("key_fingerprint_sha256")
            != payload.get("issuer_key_fingerprint")
            or proof.get("payload_sha256") != canonical_hash(payload)
            or envelope.get("receipt_hash")
            != canonical_hash({"payload": dict(payload), "proof": dict(proof)})
        ):
            raise ResearchError(failure_code, "Core receipt exact binding changed")
        require_core_receipt(
            envelope, trust=self.receipt_verifier, purpose=purpose,
            bindings=bindings,
        )
        audit_id = str(payload.get("audit_id") or "")
        audit = self.conn.execute(
            """SELECT purpose,payload_hash,key_id,created_at
               FROM template_core_receipt_audit_v1 WHERE audit_id=?""",
            (audit_id,),
        ).fetchone()
        if audit is None or tuple(audit) != (
            normalized_purpose, canonical_hash(payload), proof.get("key_id"), created_at,
        ):
            raise ResearchError(failure_code, "Core receipt Audit binding changed")
        try:
            _verify_canonical_audit_anchor(
                payload,
                purpose=normalized_purpose,
                key_id=str(proof.get("key_id") or ""),
                key_fingerprint=str(proof.get("key_fingerprint_sha256") or ""),
                core_connection=self.conn,
            )
        except ValueError as exc:
            raise ResearchError(failure_code, "Core receipt Audit chain changed") from exc
        return envelope

    def load_legacy_research_records(self, *, workspace_id: str) -> Mapping[str, Any]:
        """Project the bounded v0 ledger through a Core-owned read path."""

        observed_tables = {
            str(row[0]) for row in self.conn.execute(
                "SELECT name FROM sqlite_master WHERE type='table'"
            ).fetchall()
        }
        present = _LEGACY_RESEARCH_TABLES.intersection(observed_tables)
        if not present:
            return {"schema_state": "absent", "records": ()}
        if present != _LEGACY_RESEARCH_TABLES:
            raise ResearchError(
                "research.legacy_schema_incomplete",
                "legacy Research schema is only partially available",
            )
        for table, required_columns in _LEGACY_RESEARCH_REQUIRED_COLUMNS.items():
            columns = {
                str(row[1]) for row in self.conn.execute(
                    f"PRAGMA table_info({table})"
                ).fetchall()
            }
            if not required_columns.issubset(columns):
                raise ResearchError(
                    "research.legacy_schema_incomplete",
                    f"legacy Research table {table} lacks required columns",
                )
        definitions = (
            ("experiment", "research_experiments", "experiment_id"),
            ("trial", "research_trials", "trial_id"),
            ("attempt", "research_attempts", "attempt_id"),
            ("metric", "research_metrics", "metric_id"),
        )
        records: list[Mapping[str, Any]] = []
        for kind, table, identity_column in definitions:
            remaining = _LEGACY_RESEARCH_RECORD_LIMIT - len(records)
            rows = self.conn.execute(
                f"""SELECT * FROM {table} WHERE workspace_id=?
                    ORDER BY {identity_column} LIMIT ?""",
                (workspace_id, remaining + 1),
            ).fetchall()
            if len(rows) > remaining:
                raise ResearchError(
                    "research.legacy_source_too_large",
                    "legacy Research source exceeds the bounded dry-run limit",
                )
            for row in rows:
                value = dict(row)
                records.append({"kind": kind, "id": str(value[identity_column]), "value": value})
        remaining = _LEGACY_RESEARCH_RECORD_LIMIT - len(records)
        artifact_rows = self.conn.execute(
            """SELECT a.* FROM artifacts a
               JOIN research_attempts ra ON ra.run_id=a.run_id
               WHERE ra.workspace_id=? AND a.artifact_type='research_artifact'
               ORDER BY a.artifact_id LIMIT ?""",
            (workspace_id, remaining + 1),
        ).fetchall()
        if len(artifact_rows) > remaining:
            raise ResearchError(
                "research.legacy_source_too_large",
                "legacy Research source exceeds the bounded dry-run limit",
            )
        records.extend(
            {
                "kind": "artifact", "id": str(row["artifact_id"]),
                "value": dict(row),
            }
            for row in artifact_rows
        )
        return {"schema_state": "ready", "records": tuple(records)}

    @staticmethod
    def _research_migration_ids() -> tuple[str, ...]:
        return ("research_lab.migration.0_1_0_to_1_0_0",)

    def create_research_migration_backup_once(
        self,
        *,
        refs: CoreRefs,
        target_version: str,
        migration_ids: Sequence[str],
        prepared_action_id: str,
        approval_id: str,
        request_hash: str,
    ) -> Mapping[str, Any]:
        """Commit one immutable, signed source snapshot before migration apply."""

        from templates.research_lab.migrations import dry_run_legacy

        _require_lower_sha256(request_hash, "migration request hash")
        if target_version != "1.0.0" or tuple(migration_ids) != self._research_migration_ids():
            raise ResearchError(
                "research.migration_set_invalid",
                "exact Research migration set is required",
            )
        if self.conn.in_transaction:
            raise ResearchError(
                "research.migration_backup_transaction_invalid",
                "migration backup requires an independent top-level transaction",
            )
        migration_ids_json = json.dumps(
            list(migration_ids), ensure_ascii=False, separators=(",", ":"),
        )
        migration_ids_hash = canonical_hash(list(migration_ids))
        backup_receipt_id = f"rbkp_{request_hash[:24]}"
        with _transaction_scope(
            self.conn, "research_migration_backup", immediate=True,
        ):
            replay = self.conn.execute(
                """SELECT * FROM template_core_research_migration_backups_v1
                   WHERE request_hash=?""",
                (request_hash,),
            ).fetchone()
            if replay is not None:
                if any(
                    replay[field] != expected
                    for field, expected in {
                        "workspace_id": refs.workspace_id,
                        "project_id": refs.project_id,
                        "task_id": refs.task_id,
                        "plan_id": refs.plan_id,
                        "run_id": refs.run_id,
                        "actor_id": refs.actor_id,
                        "prepared_action_id": prepared_action_id,
                        "approval_id": approval_id,
                        "target_version": target_version,
                        "migration_ids_json": migration_ids_json,
                    }.items()
                ):
                    raise ResearchError(
                        "research.migration_backup_conflict",
                        "migration backup replay changed its immutable input",
                    )
                return self._read_research_migration_backup(replay)
            self._validate_prepared_action_preflight(
                refs=refs, tool_id="research_lab.tool.migration_apply",
                prepared_action_id=prepared_action_id,
                approval_id=approval_id, request_hash=request_hash,
                cancellation_control=False,
            )
            self.assert_core_references(
                workspace_id=refs.workspace_id,
                references={
                    "project_id": refs.project_id, "task_id": refs.task_id,
                    "plan_id": refs.plan_id, "run_id": refs.run_id,
                    "actor_id": refs.actor_id,
                },
            )
            projected = self.load_legacy_research_records(
                workspace_id=refs.workspace_id,
            )
            if projected.get("schema_state") not in {"absent", "ready"}:
                raise ResearchError(
                    "research.migration_source_unavailable",
                    "legacy Research source is unavailable",
                )
            source = tuple(projected.get("records") or ())
            preview = dry_run_legacy(source)
            if preview.get("valid") is not True:
                raise ResearchError(
                    "research.migration_dry_run_failed",
                    "migration dry-run must pass before backup",
                )
            source_hash = canonical_hash(source)
            backup_sha256 = canonical_hash({
                "workspace_id": refs.workspace_id,
                "project_id": refs.project_id,
                "target_version": target_version,
                "migration_ids": list(migration_ids),
                "source": source,
                "source_hash": source_hash,
                "dry_run_hash": preview["dry_run_hash"],
            })
            created_at = _utc_now()
            payload = {
                "backup_receipt_id": backup_receipt_id,
                "request_hash": request_hash,
                "workspace_id": refs.workspace_id,
                "project_id": refs.project_id,
                "task_id": refs.task_id,
                "plan_id": refs.plan_id,
                "run_id": refs.run_id,
                "actor_id": refs.actor_id,
                "prepared_action_id": prepared_action_id,
                "approval_id": approval_id,
                "template_id": "research_lab",
                "target_version": target_version,
                "migration_ids": list(migration_ids),
                "migration_ids_hash": migration_ids_hash,
                "source_hash": source_hash,
                "dry_run_hash": preview["dry_run_hash"],
                "backup_sha256": backup_sha256,
                "record_count": len(source),
                "verified": True,
                "created_at": created_at,
            }
            receipt = self.issuer.issue_audited(
                self.conn, payload,
                purpose="research.migration-backup-once.v1",
                created_at=created_at,
            )
            self.conn.execute(
                """INSERT INTO template_core_research_migration_backups_v1(
                       backup_receipt_id,request_hash,workspace_id,project_id,
                       task_id,plan_id,run_id,actor_id,prepared_action_id,
                       approval_id,target_version,
                       migration_ids_json,migration_ids_hash,source_json,
                       source_hash,dry_run_hash,backup_sha256,record_count,
                       receipt_json,created_at
                   ) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
                (
                    backup_receipt_id, request_hash, refs.workspace_id,
                    refs.project_id, refs.task_id, refs.plan_id, refs.run_id,
                    refs.actor_id, prepared_action_id, approval_id,
                    target_version, migration_ids_json,
                    migration_ids_hash, json.dumps(
                        source, ensure_ascii=False, sort_keys=True,
                        separators=(",", ":"), allow_nan=False,
                    ), source_hash, preview["dry_run_hash"], backup_sha256,
                    len(source), _json(receipt), created_at,
                ),
            )
            persisted = self.conn.execute(
                """SELECT * FROM template_core_research_migration_backups_v1
                   WHERE request_hash=?""", (request_hash,),
            ).fetchone()
            return self._read_research_migration_backup(persisted)

    def _read_research_migration_backup(
        self, row: sqlite3.Row,
    ) -> Mapping[str, Any]:
        try:
            receipt = json.loads(row["receipt_json"])
            migration_ids = json.loads(row["migration_ids_json"])
            source = json.loads(row["source_json"])
        except (TypeError, ValueError, json.JSONDecodeError) as exc:
            raise ResearchError(
                "research.migration_backup_integrity_invalid",
                "migration backup storage is invalid",
            ) from exc
        expected = {
            "backup_receipt_id": row["backup_receipt_id"],
            "request_hash": row["request_hash"],
            "workspace_id": row["workspace_id"],
            "project_id": row["project_id"],
            "task_id": row["task_id"],
            "plan_id": row["plan_id"],
            "run_id": row["run_id"],
            "actor_id": row["actor_id"],
            "prepared_action_id": row["prepared_action_id"],
            "approval_id": row["approval_id"],
            "template_id": "research_lab",
            "target_version": row["target_version"],
            "migration_ids": migration_ids,
            "migration_ids_hash": row["migration_ids_hash"],
            "source_hash": row["source_hash"],
            "dry_run_hash": row["dry_run_hash"],
            "backup_sha256": row["backup_sha256"],
            "record_count": row["record_count"],
            "verified": True,
            "created_at": row["created_at"],
        }
        if (
            _json(receipt) != row["receipt_json"]
            or canonical_hash(source) != row["source_hash"]
            or canonical_hash(migration_ids) != row["migration_ids_hash"]
            or len(source) != row["record_count"]
        ):
            raise ResearchError(
                "research.migration_backup_integrity_invalid",
                "migration backup hash binding changed",
            )
        return require_core_receipt(
            receipt, trust=self.receipt_verifier,
            purpose="research.migration-backup-once.v1", bindings=expected,
        )

    def get_research_migration_backup(
        self, *, request_hash: str,
    ) -> Mapping[str, Any] | None:
        row = self.conn.execute(
            """SELECT * FROM template_core_research_migration_backups_v1
               WHERE request_hash=?""", (request_hash,),
        ).fetchone()
        return None if row is None else self._read_research_migration_backup(row)

    def apply_research_migration_once(
        self,
        *,
        refs: CoreRefs,
        target_version: str,
        migration_ids: Sequence[str],
        backup_receipt_id: str,
        prepared_action_id: str,
        approval_id: str,
        request_hash: str,
    ) -> Mapping[str, Any]:
        """Atomically consume approval and materialize the backed-up v0 set."""

        from templates.research_lab.migrations import (
            dry_run_legacy, migration_checksum, transform_legacy,
            verify_migration,
        )

        _require_lower_sha256(request_hash, "migration request hash")
        if target_version != "1.0.0" or tuple(migration_ids) != self._research_migration_ids():
            raise ResearchError(
                "research.migration_set_invalid",
                "exact Research migration set is required",
            )
        migration_transaction_id = f"rmig_{request_hash[:24]}"
        with _transaction_scope(
            self.conn, "research_migration_apply", immediate=True,
        ):
            replay = self.conn.execute(
                """SELECT * FROM template_core_research_migrations_v1
                   WHERE request_hash=?""", (request_hash,),
            ).fetchone()
            if replay is not None:
                if (
                    replay["backup_receipt_id"] != backup_receipt_id
                    or replay["target_version"] != target_version
                    or json.loads(replay["migration_ids_json"])
                    != list(migration_ids)
                    or replay["prepared_action_id"] != prepared_action_id
                    or replay["approval_id"] != approval_id
                    or any(replay[field] != getattr(refs, field) for field in (
                        "workspace_id", "project_id", "task_id", "plan_id",
                        "run_id", "actor_id",
                    ))
                ):
                    raise ResearchError(
                        "research.migration_replay_conflict",
                        "migration request replay changed its authority",
                    )
                return self._read_research_migration(replay)
            backup_row = self.conn.execute(
                """SELECT * FROM template_core_research_migration_backups_v1
                   WHERE backup_receipt_id=?""", (backup_receipt_id,),
            ).fetchone()
            if backup_row is None:
                raise ResearchError(
                    "research.migration_backup_invalid",
                    "verified migration backup is required",
                )
            self._read_research_migration_backup(backup_row)
            expected_scope = {
                "request_hash": request_hash,
                "workspace_id": refs.workspace_id,
                "project_id": refs.project_id,
                "task_id": refs.task_id,
                "plan_id": refs.plan_id,
                "run_id": refs.run_id,
                "actor_id": refs.actor_id,
                "prepared_action_id": prepared_action_id,
                "approval_id": approval_id,
                "target_version": target_version,
            }
            if any(
                backup_row[key] != value
                for key, value in expected_scope.items()
            ):
                raise ResearchError(
                    "research.migration_backup_conflict",
                    "migration backup does not bind the apply authority",
                )
            source = tuple(json.loads(backup_row["source_json"]))
            preview = dry_run_legacy(source)
            current = self.load_legacy_research_records(
                workspace_id=refs.workspace_id,
            )
            if (
                preview.get("valid") is not True
                or preview.get("dry_run_hash") != backup_row["dry_run_hash"]
                or canonical_hash(source) != backup_row["source_hash"]
                or canonical_hash(tuple(current.get("records") or ()))
                != backup_row["source_hash"]
            ):
                raise ResearchError(
                    "research.migration_source_changed",
                    "legacy Research source changed after backup",
                )
            authorization = self.authorize_execute_once(
                refs=refs, tool_id="research_lab.tool.migration_apply",
                prepared_action_id=prepared_action_id,
                approval_id=approval_id, request_hash=request_hash,
            )
            authorization_payload = dict(authorization.get("payload") or {})
            migrated_at = str(authorization_payload.get("authorized_at") or "")
            transformed = tuple(
                transform_legacy(
                    item, workspace_id=refs.workspace_id,
                    project_id=refs.project_id, task_id=refs.task_id,
                    run_id=refs.run_id, migrated_at=migrated_at,
                )
                for item in source
            )
            verification = verify_migration(source, transformed)
            if verification.get("verified") is not True:
                raise ResearchError(
                    "research.migration_transform_invalid",
                    "transformed migration set failed exact verification",
                )
            operations: list[Mapping[str, Any]] = []
            for item in transformed:
                value = {
                    **dict(item.get("value") or {}),
                    "workspace_id": refs.workspace_id,
                    "project_id": refs.project_id,
                    "migration_transaction_id": migration_transaction_id,
                    "migration_request_hash": request_hash,
                    "migration_backup_receipt_id": backup_receipt_id,
                    "migration_checksum": migration_checksum(),
                    "migrated_at": migrated_at,
                    "legacy_kind": item["legacy_kind"],
                    "legacy_source_hash": item["legacy_source_hash"],
                    "legacy_read_only": True,
                    "active": True,
                    "archived": False,
                    "idempotency_key": (
                        f"migration:{request_hash}:{item['kind']}:{item['record_id']}"
                    ),
                }
                operations.append({
                    "kind": item["kind"],
                    "record_id": item["record_id"],
                    "expected_version": 0,
                    "value": value,
                })
            event = {
                "event_id": f"revt_migration_{request_hash[:24]}",
                "event_type": "research_lab.migration.applied",
                "workspace_id": refs.workspace_id,
                "project_id": refs.project_id,
                "template_id": "research_lab",
                "migration_transaction_id": migration_transaction_id,
                "migration_ids": list(migration_ids),
                "record_count": len(operations),
                "occurred_at": migrated_at,
            }
            committed = self.transact_domain_records_and_events(
                namespace="research_lab", workspace_id=refs.workspace_id,
                operations=tuple(operations), events=(event,),
            )
            bindings: list[Mapping[str, Any]] = []
            for source_item, target, receipt in zip(
                source, transformed, committed["records"], strict=True,
            ):
                record_payload = dict(receipt.get("payload") or {})
                bindings.append({
                    "source_kind": str(source_item["kind"]),
                    "source_record_id": str(source_item["id"]),
                    "source_hash": canonical_hash(dict(source_item)),
                    "target_kind": str(target["kind"]),
                    "target_record_id": str(target["record_id"]),
                    "applied_version": int(record_payload["version"]),
                    "applied_value_hash": str(record_payload["value_hash"]),
                    "record_receipt_hash": str(receipt["receipt_hash"]),
                })
            bindings.sort(key=lambda item: (
                str(item["source_kind"]), str(item["source_record_id"]),
                str(item["target_kind"]), str(item["target_record_id"]),
            ))
            bindings_hash = canonical_hash(bindings)
            readback = self._research_migration_readback(
                refs=refs, bindings=bindings, archive=False,
            )
            committed_at = migrated_at
            payload = {
                "transaction_id": migration_transaction_id,
                "migration_transaction_id": migration_transaction_id,
                "request_hash": request_hash,
                "backup_receipt_id": backup_receipt_id,
                "backup_sha256": backup_row["backup_sha256"],
                "workspace_id": refs.workspace_id,
                "project_id": refs.project_id,
                "task_id": refs.task_id,
                "plan_id": refs.plan_id,
                "run_id": refs.run_id,
                "actor_id": refs.actor_id,
                "template_id": "research_lab",
                "target_version": target_version,
                "migration_ids": list(migration_ids),
                "migration_checksum": migration_checksum(),
                "source_hash": backup_row["source_hash"],
                "dry_run_hash": backup_row["dry_run_hash"],
                "prepared_action_id": prepared_action_id,
                "approval_id": approval_id,
                "execution_lease_id": authorization_payload["execution_lease_id"],
                "authorization_receipt_hash": authorization["receipt_hash"],
                "record_count": len(bindings),
                "bindings_hash": bindings_hash,
                "readback_hash": readback["readback_hash"],
                "committed": True,
                "committed_at": committed_at,
            }
            receipt = self.issuer.issue_audited(
                self.conn, payload, purpose="research.migration-apply.v1",
                created_at=committed_at,
            )
            self.conn.execute(
                """INSERT INTO template_core_research_migrations_v1(
                       migration_transaction_id,request_hash,backup_receipt_id,
                       workspace_id,project_id,task_id,plan_id,run_id,actor_id,
                       target_version,migration_ids_json,migration_ids_hash,
                       migration_checksum,source_hash,dry_run_hash,backup_sha256,
                       prepared_action_id,approval_id,execution_lease_id,
                       authorization_receipt_hash,record_count,bindings_hash,
                       readback_hash,receipt_json,committed_at
                   ) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
                (
                    migration_transaction_id, request_hash, backup_receipt_id,
                    refs.workspace_id, refs.project_id, refs.task_id,
                    refs.plan_id, refs.run_id, refs.actor_id, target_version,
                    json.dumps(list(migration_ids), separators=(",", ":")),
                    canonical_hash(list(migration_ids)), migration_checksum(),
                    backup_row["source_hash"], backup_row["dry_run_hash"],
                    backup_row["backup_sha256"], prepared_action_id,
                    approval_id, authorization_payload["execution_lease_id"],
                    authorization["receipt_hash"], len(bindings),
                    bindings_hash, readback["readback_hash"], _json(receipt),
                    committed_at,
                ),
            )
            for binding in bindings:
                self.conn.execute(
                    """INSERT INTO template_core_research_migration_record_bindings_v1(
                           migration_transaction_id,source_kind,source_record_id,
                           source_hash,target_kind,target_record_id,
                           applied_version,applied_value_hash,record_receipt_hash
                       ) VALUES(?,?,?,?,?,?,?,?,?)""",
                    (
                        migration_transaction_id, binding["source_kind"],
                        binding["source_record_id"], binding["source_hash"],
                        binding["target_kind"], binding["target_record_id"],
                        binding["applied_version"], binding["applied_value_hash"],
                        binding["record_receipt_hash"],
                    ),
                )
            self.finalize_execution_authorization(
                refs=refs,
                execution_lease_id=authorization_payload["execution_lease_id"],
                request_hash=request_hash, outcome="completed",
                provider_side_effect_id=migration_transaction_id,
                result_summary="Research legacy migration committed",
            )
            persisted = self.conn.execute(
                """SELECT * FROM template_core_research_migrations_v1
                   WHERE request_hash=?""", (request_hash,),
            ).fetchone()
            return self._read_research_migration(persisted)

    def _research_migration_bindings(
        self, *, migration_transaction_id: str,
    ) -> list[Mapping[str, Any]]:
        rows = self.conn.execute(
            """SELECT source_kind,source_record_id,source_hash,target_kind,
                      target_record_id,applied_version,applied_value_hash,
                      record_receipt_hash
               FROM template_core_research_migration_record_bindings_v1
               WHERE migration_transaction_id=?
               ORDER BY source_kind,source_record_id,target_kind,target_record_id""",
            (migration_transaction_id,),
        ).fetchall()
        return [dict(row) for row in rows]

    def _research_migration_readback(
        self, *, refs: CoreRefs, bindings: Sequence[Mapping[str, Any]],
        archive: bool,
    ) -> Mapping[str, Any]:
        observed: list[Mapping[str, Any]] = []
        for binding in bindings:
            row = self.conn.execute(
                """SELECT version,value_json,value_hash FROM template_domain_records_v1
                   WHERE workspace_id=? AND project_id=? AND namespace='research_lab'
                     AND kind=? AND record_id=?""",
                (
                    refs.workspace_id, refs.project_id,
                    binding["target_kind"], binding["target_record_id"],
                ),
            ).fetchone()
            if row is None:
                raise ResearchError(
                    "research.migration_readback_failed",
                    "migrated record is missing from Core readback",
                )
            value = json.loads(row["value_json"])
            expected_version = int(binding["applied_version"]) + (1 if archive else 0)
            if (
                int(row["version"]) != expected_version
                or canonical_hash(value) != row["value_hash"]
                or (archive and value.get("archived") is not True)
                or (not archive and row["value_hash"] != binding["applied_value_hash"])
            ):
                raise ResearchError(
                    "research.migration_readback_failed",
                    "migrated record readback does not match its binding",
                )
            observed.append({
                "kind": binding["target_kind"],
                "record_id": binding["target_record_id"],
                "version": int(row["version"]),
                "value_hash": row["value_hash"],
                "archived": bool(value.get("archived")),
            })
        document = {
            "workspace_id": refs.workspace_id,
            "project_id": refs.project_id,
            "record_count": len(observed),
            "archived": archive,
            "records": observed,
        }
        return {**document, "readback_hash": canonical_hash(document)}

    def _read_research_migration(self, row: sqlite3.Row) -> Mapping[str, Any]:
        try:
            receipt = json.loads(row["receipt_json"])
            migration_ids = json.loads(row["migration_ids_json"])
        except (TypeError, ValueError, json.JSONDecodeError) as exc:
            raise ResearchError(
                "research.migration_integrity_invalid",
                "migration ledger storage is invalid",
            ) from exc
        bindings = self._research_migration_bindings(
            migration_transaction_id=row["migration_transaction_id"],
        )
        expected = {
            "transaction_id": row["migration_transaction_id"],
            "migration_transaction_id": row["migration_transaction_id"],
            "request_hash": row["request_hash"],
            "backup_receipt_id": row["backup_receipt_id"],
            "backup_sha256": row["backup_sha256"],
            "workspace_id": row["workspace_id"],
            "project_id": row["project_id"],
            "task_id": row["task_id"],
            "plan_id": row["plan_id"],
            "run_id": row["run_id"],
            "actor_id": row["actor_id"],
            "template_id": "research_lab",
            "target_version": row["target_version"],
            "migration_ids": migration_ids,
            "migration_checksum": row["migration_checksum"],
            "source_hash": row["source_hash"],
            "dry_run_hash": row["dry_run_hash"],
            "prepared_action_id": row["prepared_action_id"],
            "approval_id": row["approval_id"],
            "execution_lease_id": row["execution_lease_id"],
            "authorization_receipt_hash": row["authorization_receipt_hash"],
            "record_count": row["record_count"],
            "bindings_hash": row["bindings_hash"],
            "readback_hash": row["readback_hash"],
            "committed": True,
            "committed_at": row["committed_at"],
        }
        if (
            _json(receipt) != row["receipt_json"]
            or canonical_hash(migration_ids) != row["migration_ids_hash"]
            or canonical_hash(bindings) != row["bindings_hash"]
            or len(bindings) != row["record_count"]
        ):
            raise ResearchError(
                "research.migration_integrity_invalid",
                "migration ledger hash binding changed",
            )
        return require_core_receipt(
            receipt, trust=self.receipt_verifier,
            purpose="research.migration-apply.v1", bindings=expected,
        )

    def find_research_migration_by_request_hash(
        self, *, refs: CoreRefs, request_hash: str,
    ) -> Mapping[str, Any] | None:
        row = self.conn.execute(
            """SELECT * FROM template_core_research_migrations_v1
               WHERE request_hash=?""", (request_hash,),
        ).fetchone()
        if row is None:
            return None
        if any(row[field] != getattr(refs, field) for field in (
            "workspace_id", "project_id", "task_id", "plan_id", "run_id",
            "actor_id",
        )):
            raise ResearchError(
                "research.migration_replay_conflict",
                "migration replay scope changed",
            )
        return self._read_research_migration(row)

    def restore_research_migration_once(
        self,
        *,
        refs: CoreRefs,
        migration_transaction_id: str,
        backup_receipt_id: str,
        mode: str,
        prepared_action_id: str,
        approval_id: str,
        request_hash: str,
    ) -> Mapping[str, Any]:
        """Archive an unchanged migrated projection; never delete its history."""

        _require_lower_sha256(request_hash, "migration restore request hash")
        if mode not in {"rollback", "restore"}:
            raise ResearchError(
                "research.migration_restore_invalid",
                "migration restore mode is invalid",
            )
        migration_row = self.conn.execute(
            """SELECT * FROM template_core_research_migrations_v1
               WHERE migration_transaction_id=?""",
            (migration_transaction_id,),
        ).fetchone()
        if migration_row is None:
            raise ResearchError(
                "research.migration_restore_invalid",
                "migration transaction is missing",
            )
        self._read_research_migration(migration_row)
        backup_row = self.conn.execute(
            """SELECT * FROM template_core_research_migration_backups_v1
               WHERE backup_receipt_id=?""", (backup_receipt_id,),
        ).fetchone()
        if backup_row is None:
            raise ResearchError(
                "research.migration_backup_invalid",
                "migration restore lost its verified backup",
            )
        self._read_research_migration_backup(backup_row)
        if (
            migration_row["backup_receipt_id"] != backup_receipt_id
            or backup_row["backup_sha256"] != migration_row["backup_sha256"]
            or backup_row["source_hash"] != migration_row["source_hash"]
            or backup_row["dry_run_hash"] != migration_row["dry_run_hash"]
            or any(migration_row[field] != getattr(refs, field) for field in (
                "workspace_id", "project_id", "task_id", "plan_id", "run_id",
                "actor_id",
            ))
        ):
            raise ResearchError(
                "research.migration_restore_conflict",
                "migration restore authority does not match the applied migration",
            )
        restore_transaction_id = f"rrst_{request_hash[:24]}"
        with _transaction_scope(
            self.conn, "research_migration_restore", immediate=True,
        ):
            replay = self.conn.execute(
                """SELECT * FROM template_core_research_migration_restores_v1
                   WHERE request_hash=?""", (request_hash,),
            ).fetchone()
            if replay is not None:
                if (
                    replay["migration_transaction_id"]
                    != migration_transaction_id
                    or replay["backup_receipt_id"] != backup_receipt_id
                    or replay["mode"] != mode
                    or replay["prepared_action_id"] != prepared_action_id
                    or replay["approval_id"] != approval_id
                ):
                    raise ResearchError(
                        "research.migration_restore_conflict",
                        "migration restore replay changed its authority",
                    )
                return self._read_research_migration_restore(replay)
            already = self.conn.execute(
                """SELECT request_hash FROM template_core_research_migration_restores_v1
                   WHERE migration_transaction_id=?""",
                (migration_transaction_id,),
            ).fetchone()
            if already is not None:
                raise ResearchError(
                    "research.migration_restore_conflict",
                    "migration was already restored by another request",
                )
            authorization = self.authorize_execute_once(
                refs=refs, tool_id="research_lab.tool.migration_restore",
                prepared_action_id=prepared_action_id,
                approval_id=approval_id, request_hash=request_hash,
            )
            authorization_payload = dict(authorization.get("payload") or {})
            restored_at = str(authorization_payload.get("authorized_at") or "")
            bindings = self._research_migration_bindings(
                migration_transaction_id=migration_transaction_id,
            )
            operations: list[Mapping[str, Any]] = []
            for binding in bindings:
                row = self.conn.execute(
                    """SELECT version,value_json,value_hash
                       FROM template_domain_records_v1
                       WHERE workspace_id=? AND project_id=?
                         AND namespace='research_lab' AND kind=? AND record_id=?""",
                    (
                        refs.workspace_id, refs.project_id,
                        binding["target_kind"], binding["target_record_id"],
                    ),
                ).fetchone()
                if (
                    row is None
                    or int(row["version"]) != int(binding["applied_version"])
                    or row["value_hash"] != binding["applied_value_hash"]
                ):
                    raise ResearchError(
                        "research.migration_restore_revision_conflict",
                        "migrated record changed after apply; restore is unsafe",
                    )
                value = json.loads(row["value_json"])
                archived = {
                    **value,
                    "active": False,
                    "archived": True,
                    "archive_reason": "migration_restore",
                    "archived_by_restore_transaction_id": restore_transaction_id,
                    "restored_backup_receipt_id": backup_receipt_id,
                    "restored_at": restored_at,
                    "updated_at": restored_at,
                    "idempotency_key": (
                        f"migration-restore:{request_hash}:"
                        f"{binding['target_kind']}:{binding['target_record_id']}"
                    ),
                }
                operations.append({
                    "kind": binding["target_kind"],
                    "record_id": binding["target_record_id"],
                    "expected_version": int(binding["applied_version"]),
                    "value": archived,
                })
            event = {
                "event_id": f"revt_restore_{request_hash[:24]}",
                "event_type": "research_lab.migration.restored",
                "workspace_id": refs.workspace_id,
                "project_id": refs.project_id,
                "template_id": "research_lab",
                "migration_transaction_id": migration_transaction_id,
                "restore_transaction_id": restore_transaction_id,
                "mode": mode,
                "record_count": len(operations),
                "occurred_at": restored_at,
            }
            committed = self.transact_domain_records_and_events(
                namespace="research_lab", workspace_id=refs.workspace_id,
                operations=tuple(operations), events=(event,),
            )
            archive_bindings = [
                {
                    "kind": binding["target_kind"],
                    "record_id": binding["target_record_id"],
                    "version": int(dict(receipt["payload"])["version"]),
                    "value_hash": str(dict(receipt["payload"])["value_hash"]),
                    "record_receipt_hash": str(receipt["receipt_hash"]),
                }
                for binding, receipt in zip(
                    bindings, committed["records"], strict=True,
                )
            ]
            archive_bindings_hash = canonical_hash(archive_bindings)
            readback = self._research_migration_readback(
                refs=refs, bindings=bindings, archive=True,
            )
            payload = {
                "restore_transaction_id": restore_transaction_id,
                "transaction_id": restore_transaction_id,
                "migration_transaction_id": migration_transaction_id,
                "request_hash": request_hash,
                "backup_receipt_id": backup_receipt_id,
                "workspace_id": refs.workspace_id,
                "project_id": refs.project_id,
                "task_id": refs.task_id,
                "plan_id": refs.plan_id,
                "run_id": refs.run_id,
                "actor_id": refs.actor_id,
                "template_id": "research_lab",
                "mode": mode,
                "prepared_action_id": prepared_action_id,
                "approval_id": approval_id,
                "execution_lease_id": authorization_payload["execution_lease_id"],
                "authorization_receipt_hash": authorization["receipt_hash"],
                "record_count": len(bindings),
                "archive_bindings": archive_bindings,
                "archive_bindings_hash": archive_bindings_hash,
                "readback_hash": readback["readback_hash"],
                "restored": True,
                "delete_v1_records": False,
                "archive_v1_records": True,
                "restored_at": restored_at,
            }
            receipt = self.issuer.issue_audited(
                self.conn, payload, purpose="research.migration-restore.v1",
                created_at=restored_at,
            )
            self.conn.execute(
                """INSERT INTO template_core_research_migration_restores_v1(
                       restore_transaction_id,request_hash,migration_transaction_id,
                       backup_receipt_id,workspace_id,project_id,task_id,plan_id,
                       run_id,actor_id,mode,prepared_action_id,approval_id,
                       execution_lease_id,authorization_receipt_hash,
                       archive_bindings_hash,readback_hash,receipt_json,restored_at
                   ) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
                (
                    restore_transaction_id, request_hash,
                    migration_transaction_id, backup_receipt_id,
                    refs.workspace_id, refs.project_id, refs.task_id,
                    refs.plan_id, refs.run_id, refs.actor_id, mode,
                    prepared_action_id, approval_id,
                    authorization_payload["execution_lease_id"],
                    authorization["receipt_hash"], archive_bindings_hash,
                    readback["readback_hash"], _json(receipt), restored_at,
                ),
            )
            self.finalize_execution_authorization(
                refs=refs,
                execution_lease_id=authorization_payload["execution_lease_id"],
                request_hash=request_hash, outcome="completed",
                provider_side_effect_id=restore_transaction_id,
                result_summary="Research migration records archived",
            )
            persisted = self.conn.execute(
                """SELECT * FROM template_core_research_migration_restores_v1
                   WHERE request_hash=?""", (request_hash,),
            ).fetchone()
            return self._read_research_migration_restore(persisted)

    def _read_research_migration_restore(
        self, row: sqlite3.Row,
    ) -> Mapping[str, Any]:
        try:
            receipt = json.loads(row["receipt_json"])
        except (TypeError, ValueError, json.JSONDecodeError) as exc:
            raise ResearchError(
                "research.migration_restore_integrity_invalid",
                "migration restore ledger is invalid",
            ) from exc
        payload = dict(receipt.get("payload") or {})
        expected = {
            "restore_transaction_id": row["restore_transaction_id"],
            "transaction_id": row["restore_transaction_id"],
            "migration_transaction_id": row["migration_transaction_id"],
            "request_hash": row["request_hash"],
            "backup_receipt_id": row["backup_receipt_id"],
            "workspace_id": row["workspace_id"],
            "project_id": row["project_id"],
            "task_id": row["task_id"],
            "plan_id": row["plan_id"],
            "run_id": row["run_id"],
            "actor_id": row["actor_id"],
            "template_id": "research_lab",
            "mode": row["mode"],
            "prepared_action_id": row["prepared_action_id"],
            "approval_id": row["approval_id"],
            "execution_lease_id": row["execution_lease_id"],
            "authorization_receipt_hash": row["authorization_receipt_hash"],
            "archive_bindings": payload.get("archive_bindings"),
            "archive_bindings_hash": row["archive_bindings_hash"],
            "readback_hash": row["readback_hash"],
            "restored": True,
            "delete_v1_records": False,
            "archive_v1_records": True,
            "restored_at": row["restored_at"],
        }
        if (
            _json(receipt) != row["receipt_json"]
            or payload.get("record_count") is None
            or not isinstance(payload.get("archive_bindings"), list)
            or canonical_hash(payload["archive_bindings"])
            != row["archive_bindings_hash"]
        ):
            raise ResearchError(
                "research.migration_restore_integrity_invalid",
                "migration restore receipt binding changed",
            )
        expected["record_count"] = payload["record_count"]
        return require_core_receipt(
            receipt, trust=self.receipt_verifier,
            purpose="research.migration-restore.v1", bindings=expected,
        )

    def find_research_migration_restore_by_request_hash(
        self, *, refs: CoreRefs, request_hash: str,
    ) -> Mapping[str, Any] | None:
        row = self.conn.execute(
            """SELECT * FROM template_core_research_migration_restores_v1
               WHERE request_hash=?""", (request_hash,),
        ).fetchone()
        if row is None:
            return None
        if any(row[field] != getattr(refs, field) for field in (
            "workspace_id", "project_id", "task_id", "plan_id", "run_id",
            "actor_id",
        )):
            raise ResearchError(
                "research.migration_restore_conflict",
                "migration restore replay scope changed",
            )
        return self._read_research_migration_restore(row)

    def create_research_memory_candidate(
        self,
        *,
        refs: CoreRefs,
        memory_type: str,
        canonical_text: str,
        source_artifact_id: str,
        source_artifact_sha256: str,
        confidence: float,
        ttl_review_due_at: str,
        idempotency_key: str,
        created_at: str,
    ) -> Mapping[str, Any]:
        self.assert_core_references(
            workspace_id=refs.workspace_id,
            references={
                "project_id": refs.project_id, "task_id": refs.task_id,
                "plan_id": refs.plan_id, "run_id": refs.run_id,
                "actor_id": refs.actor_id,
            },
        )
        identity = {
            "workspace_id": refs.workspace_id, "project_id": refs.project_id,
            "task_id": refs.task_id, "run_id": refs.run_id,
            "actor_id": refs.actor_id, "idempotency_key": idempotency_key,
        }
        memory_id = f"mem_research_{canonical_hash(identity)[:20]}"
        canonical_text_sha256 = hashlib.sha256(canonical_text.encode("utf-8")).hexdigest()
        unsigned = {
            "memory_id": memory_id, **identity, "memory_type": memory_type,
            "canonical_text": canonical_text,
            "canonical_text_sha256": canonical_text_sha256,
            "source_artifact_id": source_artifact_id,
            "source_artifact_sha256": source_artifact_sha256,
            "confidence": confidence, "review_status": "candidate",
            "ttl_review_due_at": ttl_review_due_at,
            "created_at": created_at, "updated_at": created_at,
        }
        value = {**unsigned, "value_hash": canonical_hash(unsigned)}
        existing = self.conn.execute(
            """SELECT * FROM template_core_research_memory_candidates_v1
               WHERE workspace_id=? AND idempotency_key=?""",
            (refs.workspace_id, idempotency_key),
        ).fetchone()
        if existing is not None:
            observed = dict(existing)
            if observed != value:
                raise ResearchError(
                    "research.memory_candidate_idempotency_conflict",
                    "memory candidate idempotency key is bound to another payload",
                )
            return observed
        self.conn.execute(
            """INSERT INTO template_core_research_memory_candidates_v1(
                   memory_id,workspace_id,project_id,task_id,run_id,actor_id,
                   memory_type,canonical_text,source_artifact_id,
                   canonical_text_sha256,source_artifact_sha256,confidence,review_status,
                   ttl_review_due_at,idempotency_key,created_at,updated_at,value_hash
               ) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
            tuple(value[field] for field in (
                "memory_id", "workspace_id", "project_id", "task_id", "run_id",
                "actor_id", "memory_type", "canonical_text", "source_artifact_id",
                "canonical_text_sha256", "source_artifact_sha256", "confidence",
                "review_status", "ttl_review_due_at", "idempotency_key", "created_at",
                "updated_at", "value_hash",
            )),
        )
        readback = self.conn.execute(
            "SELECT * FROM template_core_research_memory_candidates_v1 WHERE memory_id=?",
            (memory_id,),
        ).fetchone()
        observed = dict(readback) if readback is not None else {}
        if observed != value:
            raise ResearchError(
                "research.memory_candidate_readback_invalid",
                "memory candidate insert did not produce an exact Core readback",
            )
        return observed

    def register_core_authority_record(
        self,
        *,
        authority: str,
        record_id: str,
        workspace_id: str,
        project_id: str,
        payload: Mapping[str, Any],
        created_at: str,
    ) -> None:
        if authority not in _RESEARCH_CORE_AUTHORITIES:
            raise ValueError("Research Core authority kind is not supported")
        document = dict(payload)
        required_id = f"{authority}_id"
        if (
            document.get("workspace_id") != workspace_id
            or document.get("project_id") != project_id
            or document.get(required_id) != record_id
            or "authority" in document
            or "audit_id" in document
        ):
            raise ValueError("Research Core authority payload scope is inconsistent")
        if self.conn.execute(
            """SELECT 1 FROM template_core_projects_v1
               WHERE workspace_id=? AND project_id=? AND status='active'""",
            (workspace_id, project_id),
        ).fetchone() is None:
            raise ValueError("Research project is not registered in MIS Core")
        payload_hash = canonical_hash(document)
        existing = self.conn.execute(
            """SELECT payload_hash FROM template_core_research_authority_v1
               WHERE workspace_id=? AND project_id=? AND authority_kind=? AND record_id=?""",
            (workspace_id, project_id, authority, record_id),
        ).fetchone()
        if existing is not None and existing["payload_hash"] != payload_hash:
            raise ValueError("Research Core authority record is immutable")
        self.conn.execute(
            """INSERT INTO template_core_research_authority_v1(
                   workspace_id,project_id,authority_kind,record_id,payload_json,
                   payload_hash,status,created_at
               ) VALUES(?,?,?,?,?,?,'active',?)
               ON CONFLICT(workspace_id,project_id,authority_kind,record_id) DO NOTHING""",
            (
                workspace_id,
                project_id,
                authority,
                record_id,
                _json(document),
                payload_hash,
                created_at,
            ),
        )
        self.conn.commit()

    def get_core_authority_record(
        self, *, authority: str, record_id: str, workspace_id: str
    ) -> Mapping[str, Any] | None:
        owns_transaction = not self.conn.in_transaction
        if authority not in _RESEARCH_CORE_AUTHORITIES:
            raise ValueError("Research Core authority kind is not supported")
        rows = self.conn.execute(
            """SELECT project_id,payload_json,payload_hash,created_at
               FROM template_core_research_authority_v1
               WHERE workspace_id=? AND authority_kind=? AND record_id=? AND status='active'""",
            (workspace_id, authority, record_id),
        ).fetchall()
        if not rows:
            return None
        if len(rows) != 1:
            raise ValueError("Research Core authority record has ambiguous project scope")
        row = rows[0]
        payload = json.loads(row["payload_json"])
        if canonical_hash(payload) != row["payload_hash"]:
            raise ValueError("Research Core authority record failed stored hash readback")
        envelope = self.issuer.issue_audited(
            self.conn,
            payload,
            purpose=f"research.core-authority.{authority}.v1",
            created_at=row["created_at"],
        )
        if owns_transaction:
            self.conn.commit()
        return envelope

    def authorize_research_action(
        self, *, action: str, refs: CoreRefs
    ) -> Mapping[str, Any]:
        """Resolve one exact Core-owned permission grant; caller grants never count."""

        scope = _RESEARCH_PERMISSION_SCOPES.get(action)
        if scope is None:
            raise PermissionError("Research action is not registered in Core policy")
        self._assert_core_references_with_run_statuses(
            workspace_id=refs.workspace_id,
            references={
                "project_id": refs.project_id,
                "task_id": refs.task_id,
                "plan_id": refs.plan_id,
                "run_id": refs.run_id,
                "actor_id": refs.actor_id,
            },
            allowed_run_statuses=(
                {
                    "running", "waiting_approval", "blocked", "completed",
                    "failed", "canceled",
                }
                if action == "research_lab.permission.compute.cancel"
                else {"running", "completed"}
            ),
        )
        scope_id = {
            "template": "research_lab",
            "project": refs.project_id,
            "run": refs.run_id,
        }[scope]
        rows = self.conn.execute(
            """SELECT record_id,payload_json,payload_hash,created_at
               FROM template_core_research_authority_v1
               WHERE workspace_id=? AND project_id=? AND authority_kind='permission'
                 AND status='active'""",
            (refs.workspace_id, refs.project_id),
        ).fetchall()
        applicable: list[tuple[sqlite3.Row, Mapping[str, Any]]] = []
        for row in rows:
            payload = json.loads(row["payload_json"])
            if canonical_hash(payload) != row["payload_hash"]:
                raise PermissionError("Research Core permission readback failed integrity")
            if (
                payload.get("workspace_id") == refs.workspace_id
                and payload.get("project_id") == refs.project_id
                and payload.get("permission_id") == row["record_id"]
                and payload.get("template_id") == "research_lab"
                and payload.get("actor_id") == refs.actor_id
                and payload.get("action") == action
                and payload.get("scope") == scope
                and payload.get("scope_id") == scope_id
            ):
                applicable.append((row, payload))
        if len(applicable) != 1 or applicable[0][1].get("decision") != "allow":
            raise PermissionError("Research Core permission is missing, denied, or ambiguous")
        row, permission = applicable[0]
        decision = {
            "workspace_id": refs.workspace_id,
            "project_id": refs.project_id,
            "task_id": refs.task_id,
            "plan_id": refs.plan_id,
            "run_id": refs.run_id,
            "actor_id": refs.actor_id,
            "template_id": "research_lab",
            "permission_id": permission["permission_id"],
            "action": action,
            "scope": scope,
            "scope_id": scope_id,
            "decision": "allow",
        }
        return self.issuer.issue_audited(
            self.conn,
            decision,
            purpose="research.permission-decision.v1",
            created_at=row["created_at"],
        )

    def configure_research_compute_target(
        self,
        *,
        workspace_id: str,
        project_id: str,
        compute_target_id: str,
        executor: str,
        budget_allowed: bool,
        concurrency_allowed: bool,
        retry_allowed: bool,
        approval_satisfied: bool,
        max_attempt_number: int,
        configured_at: str,
    ) -> None:
        decisions = (
            budget_allowed,
            concurrency_allowed,
            retry_allowed,
            approval_satisfied,
        )
        if executor not in {"local", "ssh", "slurm"}:
            raise ValueError("Research compute target executor is invalid")
        if any(type(value) is not bool for value in decisions):
            raise TypeError("Research compute target decisions must be booleans")
        if isinstance(max_attempt_number, bool) or max_attempt_number < 1:
            raise ValueError("Research compute target max attempt is invalid")
        changed = self.conn.execute(
            """INSERT INTO template_core_research_compute_targets_v1(
                   workspace_id,project_id,compute_target_id,executor,status,
                   budget_allowed,concurrency_allowed,retry_allowed,approval_satisfied,
                   max_attempt_number,configured_at
               ) VALUES(?,?,?,?,'active',?,?,?,?,?,?)
               ON CONFLICT(workspace_id,project_id,compute_target_id) DO UPDATE SET
                   executor=excluded.executor,status='active',
                   budget_allowed=excluded.budget_allowed,
                   concurrency_allowed=excluded.concurrency_allowed,
                   retry_allowed=excluded.retry_allowed,
                   approval_satisfied=excluded.approval_satisfied,
                   max_attempt_number=excluded.max_attempt_number,
                   configured_at=excluded.configured_at
               WHERE template_core_research_compute_targets_v1.status='disabled'""",
            (
                workspace_id,
                project_id,
                compute_target_id,
                executor,
                *(int(value) for value in decisions),
                max_attempt_number,
                configured_at,
            ),
        ).rowcount
        if changed != 1:
            self.conn.rollback()
            raise ValueError("Active Research compute target policy is immutable")
        self.conn.commit()

    def authorize_research_attempt(
        self,
        *,
        workspace_id: str,
        project_id: str,
        task_id: str,
        run_id: str,
        executor: str,
        compute_target_id: str,
        trial_id: str,
        attempt_number: int,
    ) -> Mapping[str, Any]:
        owns_transaction = not self.conn.in_transaction
        request = {
            "workspace_id": workspace_id,
            "project_id": project_id,
            "task_id": task_id,
            "plan_id": _run_plan_id(run_id, self.conn),
            "run_id": run_id,
            "executor": executor,
            "compute_target_id": compute_target_id,
            "trial_id": trial_id,
            "attempt_number": attempt_number,
        }
        request_hash = canonical_hash(request)
        target = self.conn.execute(
            """SELECT * FROM template_core_research_compute_targets_v1
               WHERE workspace_id=? AND project_id=? AND compute_target_id=?""",
            (workspace_id, project_id, compute_target_id),
        ).fetchone()
        task = self.conn.execute(
            "SELECT workspace_id FROM tasks WHERE task_id=?", (task_id,)
        ).fetchone()
        run = self.conn.execute(
            "SELECT workspace_id,task_id,status FROM runs WHERE run_id=?", (run_id,)
        ).fetchone()
        target_verified = bool(
            target is not None
            and target["status"] == "active"
            and target["executor"] == executor
            and task is not None
            and task["workspace_id"] == workspace_id
            and run is not None
            and run["workspace_id"] == workspace_id
            and run["task_id"] == task_id
            and run["status"] == "running"
        )
        within_retry = bool(
            target is not None
            and not isinstance(attempt_number, bool)
            and 1 <= attempt_number <= int(target["max_attempt_number"])
        )
        flags = {
            "target_verified": target_verified,
            "budget_allowed": bool(target and target["budget_allowed"]),
            "concurrency_allowed": bool(target and target["concurrency_allowed"]),
            "retry_allowed": bool(target and target["retry_allowed"] and within_retry),
            "approval_satisfied": bool(target and target["approval_satisfied"]),
        }
        existing = self.conn.execute(
            """SELECT receipt_json FROM template_core_research_admissions_v1
               WHERE request_hash=?""",
            (request_hash,),
        ).fetchone()
        if existing is not None:
            cached = json.loads(existing["receipt_json"])
            cached_decision = str(dict(cached.get("payload") or {}).get("decision") or "")
            if cached_decision == "allow" and not all(flags.values()):
                raise ResearchError(
                    "research.attempt_admission_denied",
                    "cached Research attempt admission no longer satisfies current policy",
                )
            if cached_decision != "deny" or not all(flags.values()):
                return cached
        payload = {
            **request,
            **flags,
            "policy_configured_at": None if target is None else target["configured_at"],
            "decision": "allow" if all(flags.values()) else "deny",
            "request_hash": request_hash,
        }
        created_at = _utc_now()
        try:
            envelope = self.issuer.issue_audited(
                self.conn,
                payload,
                purpose="research.attempt-admission.v1",
                created_at=created_at,
            )
            if existing is None:
                self.conn.execute(
                    """INSERT INTO template_core_research_admissions_v1(
                           request_hash,workspace_id,project_id,run_id,decision,
                           receipt_json,evaluated_at
                       ) VALUES(?,?,?,?,?,?,?)""",
                    (
                        request_hash, workspace_id, project_id, run_id,
                        payload["decision"], _json(envelope), created_at,
                    ),
                )
            else:
                changed = self.conn.execute(
                    """UPDATE template_core_research_admissions_v1
                       SET decision='allow',receipt_json=?,evaluated_at=?
                       WHERE request_hash=? AND decision='deny'""",
                    (_json(envelope), created_at, request_hash),
                ).rowcount
                if changed != 1:
                    raise ResearchError(
                        "research.attempt_admission_conflict",
                        "attempt admission policy changed concurrently",
                    )
            if owns_transaction:
                self.conn.commit()
            return envelope
        except sqlite3.IntegrityError:
            if not owns_transaction:
                raise
            self.conn.rollback()
            row = self.conn.execute(
                """SELECT receipt_json FROM template_core_research_admissions_v1
                   WHERE request_hash=?""",
                (request_hash,),
            ).fetchone()
            if row is None:
                raise
            return json.loads(row["receipt_json"])

    def authorize_execute_once(
        self,
        *,
        refs: CoreRefs,
        tool_id: str,
        prepared_action_id: str,
        approval_id: str,
        request_hash: str,
    ) -> Mapping[str, Any]:
        """Consume one exact launch PreparedAction and require a resumable Run."""

        return self._authorize_prepared_action_once(
            refs=refs, tool_id=tool_id,
            prepared_action_id=prepared_action_id, approval_id=approval_id,
            request_hash=request_hash, cancellation_control=False,
        )

    def _validate_prepared_action_preflight(
        self,
        *,
        refs: CoreRefs,
        tool_id: str,
        prepared_action_id: str,
        approval_id: str,
        request_hash: str,
        cancellation_control: bool,
    ) -> None:
        """Run the exact approval-wall claim logic, then roll it back.

        The caller must hold the write transaction.  This gives durable backup
        creation the same validation as execution without consuming the action;
        apply later claims it atomically with the domain commit.
        """

        if not self.conn.in_transaction:
            raise RuntimeError(
                "Research PreparedAction preflight requires a caller transaction"
            )
        savepoint = f"research_pa_preflight_{secrets.token_hex(8)}"
        self.conn.execute(f"SAVEPOINT {savepoint}")
        try:
            self._authorize_prepared_action_once(
                refs=refs, tool_id=tool_id,
                prepared_action_id=prepared_action_id,
                approval_id=approval_id, request_hash=request_hash,
                cancellation_control=cancellation_control,
            )
        except Exception:
            self.conn.execute(f"ROLLBACK TO SAVEPOINT {savepoint}")
            self.conn.execute(f"RELEASE SAVEPOINT {savepoint}")
            raise
        self.conn.execute(f"ROLLBACK TO SAVEPOINT {savepoint}")
        self.conn.execute(f"RELEASE SAVEPOINT {savepoint}")

    def authorize_cancel_once(
        self,
        *,
        refs: CoreRefs,
        prepared_action_id: str,
        approval_id: str,
        request_hash: str,
    ) -> Mapping[str, Any]:
        """Consume an exact stop-control approval without reviving its Run."""

        return self._authorize_prepared_action_once(
            refs=refs, tool_id="research_lab.tool.local_cancel_intent",
            prepared_action_id=prepared_action_id, approval_id=approval_id,
            request_hash=request_hash, cancellation_control=True,
        )

    def _authorize_prepared_action_once(
        self,
        *,
        refs: CoreRefs,
        tool_id: str,
        prepared_action_id: str,
        approval_id: str,
        request_hash: str,
        cancellation_control: bool,
    ) -> Mapping[str, Any]:
        """Consume one exact approved PreparedAction into a signed execution lease."""

        workspace_id = refs.workspace_id
        project_id = refs.project_id
        task_id = refs.task_id
        plan_id = refs.plan_id
        run_id = refs.run_id
        actor_id = refs.actor_id
        _require_lower_sha256(request_hash, "execution request hash")
        for label, value in (
            ("workspace_id", workspace_id),
            ("project_id", project_id),
            ("task_id", task_id),
            ("plan_id", plan_id),
            ("run_id", run_id),
            ("actor_id", actor_id),
            ("tool_id", tool_id),
            ("prepared_action_id", prepared_action_id),
            ("approval_id", approval_id),
        ):
            if not isinstance(value, str) or _RESEARCH_SAFE_ID.fullmatch(value) is None:
                raise ResearchError(
                    "research.execution_authorization_invalid",
                    f"{label} is invalid",
                )
        with _transaction_scope(
            self.conn, "research_execution_authorization", immediate=True,
        ):
            replay = self.conn.execute(
                """SELECT * FROM template_core_research_execution_authorizations_v1
                   WHERE workspace_id=? AND request_hash=?""",
                (workspace_id, request_hash),
            ).fetchone()
            if replay is not None:
                if (
                    replay["project_id"] != project_id
                    or replay["task_id"] != task_id
                    or replay["plan_id"] != plan_id
                    or replay["run_id"] != run_id
                    or replay["actor_id"] != actor_id
                    or replay["tool_id"] != tool_id
                    or replay["prepared_action_id"] != prepared_action_id
                    or replay["approval_id"] != approval_id
                ):
                    raise ResearchError(
                        "research.execution_authorization_conflict",
                        "execution request hash is already bound to another authority",
                    )
                self._read_execution_authorization(replay)
                raise ResearchError(
                    "research.execution_authorization_already_claimed",
                    "execution authorization was already claimed; reconcile it instead of launching again",
                )

            action = self.conn.execute(
                "SELECT * FROM prepared_actions WHERE action_id=?",
                (prepared_action_id,),
            ).fetchone()
            approval = self.conn.execute(
                "SELECT * FROM approvals WHERE approval_id=?",
                (approval_id,),
            ).fetchone()
            if action is None or approval is None:
                raise ResearchError(
                    "research.execution_authorization_denied",
                    "PreparedAction or Approval is missing",
                )
            action_data = dict(action)
            approval_data = dict(approval)
            stored_args = prepared_action_stored_args(action_data)
            if set(stored_args) != {"request_hash", "tool_id", "project_id"}:
                raise ResearchError(
                    "research.execution_authorization_denied",
                    "PreparedAction arguments do not use the frozen Research schema",
                )
            expected_args = {
                "request_hash": request_hash,
                "tool_id": tool_id,
                "project_id": str(stored_args["project_id"]),
            }
            verification = prepared_action_hash_verification(action_data)
            approver_user_id = str(approval_data.get("approver_user_id") or "")
            if approver_user_id.startswith("husr_"):
                approver = self.conn.execute(
                    """SELECT 1 FROM human_accounts
                       WHERE account_id=? AND workspace_id=? AND status='active'""",
                    (approver_user_id, workspace_id),
                ).fetchone()
            else:
                approver = self.conn.execute(
                    "SELECT 1 FROM users WHERE user_id=?", (approver_user_id,)
                ).fetchone()
            now = datetime.now(timezone.utc)
            expiries: list[datetime] = []
            for raw_expiry in (action_data.get("expires_at"), approval_data.get("expires_at")):
                if raw_expiry:
                    try:
                        parsed = datetime.fromisoformat(
                            str(raw_expiry).replace("Z", "+00:00")
                        )
                    except ValueError as exc:
                        raise ResearchError(
                            "research.execution_authorization_denied",
                            "PreparedAction or Approval expiry is invalid",
                        ) from exc
                    if parsed.tzinfo is None or parsed.utcoffset() is None:
                        raise ResearchError(
                            "research.execution_authorization_denied",
                            "PreparedAction or Approval expiry is not timezone-aware",
                        )
                    expiries.append(parsed)
            if (
                action_data.get("workspace_id") != workspace_id
                or action_data.get("task_id") != task_id
                or action_data.get("run_id") != run_id
                or action_data.get("requested_by_agent_id") != actor_id
                or action_data.get("approval_id") != approval_id
                or action_data.get("status") != "approved"
                or action_data.get("consumed_at") is not None
                or action_data.get("action_type") != tool_id
                or stored_args != expected_args
                or verification.get("match") is not True
                or approval_data.get("decision") != "approved"
                or approval_data.get("task_id") != action_data.get("task_id")
                or approval_data.get("run_id") != action_data.get("run_id")
                or approval_data.get("requested_by_agent_id")
                != action_data.get("requested_by_agent_id")
                or approver is None
                or approver_user_id == action_data.get("requested_by_agent_id")
                or approval_data.get("subject_type") != "prepared_action"
                or approval_data.get("subject_id") != prepared_action_id
                or approval_data.get("subject_hash") != action_data.get("action_hash")
                or any(expiry <= now for expiry in expiries)
            ):
                raise ResearchError(
                    "research.execution_authorization_denied",
                    "PreparedAction/Approval does not exactly authorize execution",
                )
            run_status = self.conn.execute(
                "SELECT status FROM runs WHERE run_id=?", (run_id,)
            ).fetchone()
            allowed_run_statuses = (
                {
                    "running", "waiting_approval", "blocked", "completed",
                    "failed", "canceled",
                }
                if cancellation_control
                else {"running", "waiting_approval"}
            )
            if run_status is None or run_status["status"] not in allowed_run_statuses:
                raise ResearchError(
                    "research.execution_authorization_denied",
                    "PreparedAction execution is not valid for the Core Run state",
                )
            if run_status["status"] == "waiting_approval" and not cancellation_control:
                self.conn.execute(
                    """UPDATE runs SET status='running',approval_required=0
                       WHERE run_id=? AND status='waiting_approval'""",
                    (run_id,),
                )
                self.conn.execute(
                    """UPDATE tasks SET status='running',updated_at=?
                       WHERE task_id=? AND status='waiting_approval'""",
                    (_utc_now(), task_id),
                )
            self._assert_core_references_with_run_statuses(
                workspace_id=workspace_id,
                references={
                    "project_id": project_id,
                    "task_id": task_id,
                    "plan_id": plan_id,
                    "run_id": run_id,
                    "actor_id": actor_id,
                },
                allowed_run_statuses=allowed_run_statuses,
            )
            if (
                expected_args["project_id"] != project_id
                or _run_plan_id(run_id, self.conn) != plan_id
            ):
                raise ResearchError(
                    "research.execution_authorization_denied",
                    "PreparedAction does not bind the authenticated Core project and plan",
                )
            authorized_at = _utc_now()
            lease_id = f"pa_lease_research_{canonical_hash({'action_hash': action_data['action_hash'], 'request_hash': request_hash})[:24]}"
            lease_expires_at = min(expiries).isoformat() if expiries else (
                now + timedelta(minutes=15)
            ).isoformat()
            try:
                self.conn.execute(
                    """INSERT INTO prepared_action_execution_leases(
                           lease_id,action_id,workspace_id,requested_by_agent_id,
                           action_hash,status,started_at,expires_at,
                           completed_at,failure_reason
                       ) VALUES(?,?,?,?,?,'executing',?,?,NULL,NULL)""",
                    (
                        lease_id, prepared_action_id, workspace_id,
                        action_data["requested_by_agent_id"], action_data["action_hash"],
                        authorized_at, lease_expires_at,
                    ),
                )
            except sqlite3.IntegrityError as exc:
                raise ResearchError(
                    "research.execution_authorization_conflict",
                    "PreparedAction execution was already claimed",
                ) from exc
            payload = {
                "workspace_id": workspace_id,
                "project_id": project_id,
                "task_id": action_data["task_id"],
                "plan_id": plan_id,
                "run_id": action_data["run_id"],
                "actor_id": action_data["requested_by_agent_id"],
                "tool_id": tool_id,
                "prepared_action_id": prepared_action_id,
                "approval_id": approval_id,
                "action_hash": action_data["action_hash"],
                "execution_lease_id": lease_id,
                "request_hash": request_hash,
                "decision": "allow",
                "executed_once": True,
                "authorized_at": authorized_at,
            }
            receipt = self.issuer.issue_audited(
                self.conn, payload,
                purpose="research.execution-authorization.v1",
                created_at=authorized_at,
            )
            self.conn.execute(
                """INSERT INTO template_core_research_execution_authorizations_v1(
                       request_hash,workspace_id,task_id,run_id,actor_id,tool_id,
                       project_id,plan_id,
                       prepared_action_id,approval_id,action_hash,
                       execution_lease_id,receipt_json,authorized_at
                   ) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
                (
                    request_hash, workspace_id, action_data["task_id"],
                    action_data["run_id"], action_data["requested_by_agent_id"],
                    tool_id, project_id, plan_id, prepared_action_id, approval_id,
                    action_data["action_hash"], lease_id, _json(receipt),
                    authorized_at,
                ),
            )
            return receipt

    def _read_execution_authorization(self, row: sqlite3.Row) -> Mapping[str, Any]:
        receipt = self._verify_execution_authorization_receipt(row)
        payload = dict(receipt.get("payload") or {})
        action = self.conn.execute(
            "SELECT * FROM prepared_actions WHERE action_id=?",
            (row["prepared_action_id"],),
        ).fetchone()
        approval = self.conn.execute(
            "SELECT * FROM approvals WHERE approval_id=?",
            (row["approval_id"],),
        ).fetchone()
        if action is None or approval is None:
            raise ResearchError(
                "research.execution_authorization_integrity_invalid",
                "execution authorization authority readback is missing",
            )
        action_data = dict(action)
        approval_data = dict(approval)
        approver_user_id = str(approval_data.get("approver_user_id") or "")
        if approver_user_id.startswith("husr_"):
            approver = self.conn.execute(
                """SELECT 1 FROM human_accounts
                   WHERE account_id=? AND workspace_id=? AND status='active'""",
                (approver_user_id, row["workspace_id"]),
            ).fetchone()
        else:
            approver = self.conn.execute(
                "SELECT 1 FROM users WHERE user_id=?", (approver_user_id,)
            ).fetchone()
        run = self.conn.execute(
            "SELECT status FROM runs WHERE run_id=?", (row["run_id"],)
        ).fetchone()
        allowed_run_statuses = (
            {
                "running", "waiting_approval", "blocked", "completed",
                "failed", "canceled",
            }
            if row["tool_id"] == "research_lab.tool.local_cancel_intent"
            else {"running"}
        )
        if (
            prepared_action_hash_verification(action_data).get("match") is not True
            or action_data.get("workspace_id") != row["workspace_id"]
            or action_data.get("task_id") != row["task_id"]
            or action_data.get("run_id") != row["run_id"]
            or action_data.get("requested_by_agent_id") != row["actor_id"]
            or action_data.get("action_type") != row["tool_id"]
            or action_data.get("approval_id") != row["approval_id"]
            or action_data.get("action_hash") != row["action_hash"]
            or action_data.get("status") != "approved"
            or approval_data.get("decision") != "approved"
            or approval_data.get("task_id") != row["task_id"]
            or approval_data.get("run_id") != row["run_id"]
            or approval_data.get("requested_by_agent_id") != row["actor_id"]
            or approver is None
            or approver_user_id == row["actor_id"]
            or approval_data.get("subject_type") != "prepared_action"
            or approval_data.get("subject_id") != row["prepared_action_id"]
            or approval_data.get("subject_hash") != row["action_hash"]
            or run is None
            or run["status"] not in allowed_run_statuses
        ):
            raise ResearchError(
                "research.execution_authorization_integrity_invalid",
                "execution authorization authority readback changed",
            )
        lease = self.conn.execute(
            """SELECT action_id,workspace_id,requested_by_agent_id,action_hash,
                      status,expires_at
               FROM prepared_action_execution_leases WHERE lease_id=?""",
            (row["execution_lease_id"],),
        ).fetchone()
        if lease is None or tuple(lease)[:5] != (
            row["prepared_action_id"], row["workspace_id"], row["actor_id"],
            row["action_hash"], "executing",
        ):
            raise ResearchError(
                "research.execution_authorization_integrity_invalid",
                "execution authorization lease binding changed",
            )
        now = datetime.now(timezone.utc)
        for raw_expiry in (
            action_data.get("expires_at"), approval_data.get("expires_at"),
            lease["expires_at"],
        ):
            if not raw_expiry:
                continue
            try:
                expiry = datetime.fromisoformat(str(raw_expiry).replace("Z", "+00:00"))
            except ValueError as exc:
                raise ResearchError(
                    "research.execution_authorization_integrity_invalid",
                    "execution authorization expiry changed",
                ) from exc
            if expiry.tzinfo is None or expiry.utcoffset() is None or expiry <= now:
                raise ResearchError(
                    "research.execution_authorization_integrity_invalid",
                    "execution authorization is expired",
                )
        return receipt

    def _verify_execution_authorization_receipt(
        self, row: sqlite3.Row,
    ) -> Mapping[str, Any]:
        """Verify immutable signed history without re-opening a launch gate."""

        if self.receipt_verifier is None:
            raise ResearchError(
                "research.execution_authorization_integrity_invalid",
                "execution authorization replay requires a Core receipt verifier",
            )
        try:
            receipt = json.loads(row["receipt_json"])
        except (TypeError, ValueError, json.JSONDecodeError) as exc:
            raise ResearchError(
                "research.execution_authorization_integrity_invalid",
                "execution authorization receipt is invalid",
            ) from exc
        payload = dict(receipt.get("payload") or {})
        expected = {
            "workspace_id": row["workspace_id"],
            "project_id": row["project_id"],
            "task_id": row["task_id"],
            "plan_id": row["plan_id"],
            "run_id": row["run_id"],
            "actor_id": row["actor_id"],
            "tool_id": row["tool_id"],
            "prepared_action_id": row["prepared_action_id"],
            "approval_id": row["approval_id"],
            "action_hash": row["action_hash"],
            "execution_lease_id": row["execution_lease_id"],
            "request_hash": row["request_hash"],
            "decision": "allow",
            "executed_once": True,
            "authorized_at": row["authorized_at"],
        }
        if (
            _json(receipt) != row["receipt_json"]
            or any(payload.get(key) != value for key, value in expected.items())
        ):
            raise ResearchError(
                "research.execution_authorization_integrity_invalid",
                "execution authorization binding changed",
            )
        verified = require_core_receipt(
            receipt,
            trust=self.receipt_verifier,
            purpose="research.execution-authorization/v1",
            bindings=expected,
        )
        if verified.get("authorized_at") != row["authorized_at"]:
            raise ResearchError(
                "research.execution_authorization_integrity_invalid",
                "execution authorization timestamp binding changed",
            )
        audit_id = str(payload.get("audit_id") or "")
        audit = self.conn.execute(
            """SELECT purpose,payload_hash,key_id,created_at
               FROM template_core_receipt_audit_v1 WHERE audit_id=?""",
            (audit_id,),
        ).fetchone()
        proof = dict(receipt.get("proof") or {})
        if audit is None or tuple(audit) != (
            "research.execution-authorization.v1", canonical_hash(payload),
            proof.get("key_id"), row["authorized_at"],
        ):
            raise ResearchError(
                "research.execution_authorization_integrity_invalid",
                "execution authorization Audit binding changed",
            )
        try:
            _verify_canonical_audit_anchor(
                payload,
                purpose="research.execution-authorization.v1",
                key_id=str(proof.get("key_id") or ""),
                key_fingerprint=str(proof.get("key_fingerprint_sha256") or ""),
                core_connection=self.conn,
            )
        except ValueError as exc:
            raise ResearchError(
                "research.execution_authorization_integrity_invalid",
                "execution authorization Audit chain changed",
            ) from exc
        return receipt

    def finalize_execution_authorization(
        self,
        *,
        refs: CoreRefs,
        execution_lease_id: str,
        request_hash: str,
        outcome: str,
        provider_side_effect_id: str,
        result_summary: str,
    ) -> None:
        """Close an execution claim exactly once after durable terminal evidence."""

        if outcome not in {"completed", "failed"}:
            raise ResearchError(
                "research.execution_finalization_invalid",
                "execution finalization outcome is invalid",
            )
        _require_lower_sha256(request_hash, "execution request hash")
        if (
            _RESEARCH_SAFE_ID.fullmatch(execution_lease_id) is None
            or not isinstance(provider_side_effect_id, str)
            or _RESEARCH_SAFE_ID.fullmatch(provider_side_effect_id) is None
            or not isinstance(result_summary, str)
            or not result_summary.strip()
            or len(result_summary) > 512
        ):
            raise ResearchError(
                "research.execution_finalization_invalid",
                "execution finalization evidence is invalid",
            )
        with _transaction_scope(
            self.conn, "research_execution_finalization", immediate=True,
        ):
            authorization = self.conn.execute(
                """SELECT * FROM template_core_research_execution_authorizations_v1
                   WHERE workspace_id=? AND request_hash=?""",
                (refs.workspace_id, request_hash),
            ).fetchone()
            if authorization is None:
                raise ResearchError(
                    "research.execution_finalization_denied",
                    "execution authorization is missing",
                )
            if any(
                authorization[field] != getattr(refs, field)
                for field in (
                    "workspace_id", "project_id", "task_id", "plan_id",
                    "run_id", "actor_id",
                )
            ) or authorization["execution_lease_id"] != execution_lease_id:
                raise ResearchError(
                    "research.execution_finalization_denied",
                    "terminal evidence does not bind the authorized Core scope",
                )
            # Launch admission is a point-in-time decision.  Terminal evidence
            # must verify the immutable signed authorization history, but must
            # not attempt to reopen that launch gate after a long-running job
            # has crossed an approval or lease expiry.
            self._verify_execution_authorization_receipt(authorization)
            completed_at = _utc_now()
            lease = self.conn.execute(
                """UPDATE prepared_action_execution_leases
                   SET status=?,completed_at=?,failure_reason=?
                   WHERE lease_id=? AND action_id=? AND status='executing'""",
                (
                    outcome, completed_at,
                    result_summary if outcome == "failed" else None,
                    execution_lease_id, authorization["prepared_action_id"],
                ),
            )
            if lease.rowcount != 1:
                raise ResearchError(
                    "research.execution_finalization_conflict",
                    "execution lease is not open",
                )
            action = self.conn.execute(
                """UPDATE prepared_actions
                   SET status='consumed',consumed_at=?,provider_side_effect_id=?,
                       result_summary=?
                   WHERE action_id=?
                     AND status IN ('approved','rejected','expired')
                     AND consumed_at IS NULL""",
                (
                    completed_at, provider_side_effect_id, result_summary,
                    authorization["prepared_action_id"],
                ),
            )
            if action.rowcount != 1:
                raise ResearchError(
                    "research.execution_finalization_conflict",
                    "PreparedAction is not open",
                )

    def reserve_local_execution(
        self,
        *,
        refs: CoreRefs,
        attempt_id: str,
        request_hash: str,
        authorization_receipt: Mapping[str, Any],
        spec: Mapping[str, Any],
    ) -> Mapping[str, Any]:
        """Persist a launch intent before any process creation side effect."""

        _require_lower_sha256(request_hash, "execution request hash")
        if _RESEARCH_SAFE_ID.fullmatch(attempt_id) is None:
            raise ResearchError(
                "research.local_execution_invalid", "local attempt id is invalid",
            )
        spec_value = json.loads(_json(spec))
        reject_sensitive_text(_json(spec_value), path="local_execution.spec")
        spec_hash = canonical_hash(spec_value)
        verified = require_core_receipt(
            authorization_receipt,
            trust=self.receipt_verifier,
            purpose="research.execution-authorization/v1",
            bindings={
                **{
                    field: getattr(refs, field)
                    for field in refs.__dataclass_fields__
                },
                "request_hash": request_hash,
                "decision": "allow",
                "executed_once": True,
            },
        )
        execution_id = (
            "local_exec_"
            + canonical_hash({
                "workspace_id": refs.workspace_id,
                "project_id": refs.project_id,
                "attempt_id": attempt_id,
                "request_hash": request_hash,
            })[:24]
        )
        created_at = _utc_now()
        with _transaction_scope(
            self.conn, "research_local_execution_reserve", immediate=True,
        ):
            authority = self.conn.execute(
                """SELECT * FROM template_core_research_execution_authorizations_v1
                   WHERE workspace_id=? AND request_hash=?""",
                (refs.workspace_id, request_hash),
            ).fetchone()
            if authority is None or any(
                authority[field] != getattr(refs, field)
                for field in refs.__dataclass_fields__
            ) or any(
                authority[field] != verified.get(field)
                for field in (
                    "execution_lease_id", "prepared_action_id", "approval_id",
                )
            ):
                raise ResearchError(
                    "research.local_execution_authorization_invalid",
                    "local execution does not bind its stored Core authorization",
                )
            existing = self.conn.execute(
                """SELECT * FROM template_core_research_local_executions_v1
                   WHERE workspace_id=? AND request_hash=?""",
                (refs.workspace_id, request_hash),
            ).fetchone()
            if existing is not None:
                value = self._read_local_execution(existing)
                if (
                    value["attempt_id"] != attempt_id
                    or value["spec_hash"] != spec_hash
                ):
                    raise ResearchError(
                        "research.local_execution_conflict",
                        "local execution idempotency binding changed",
                    )
                return value
            self.conn.execute(
                """INSERT INTO template_core_research_local_executions_v1(
                       execution_id,workspace_id,project_id,task_id,plan_id,run_id,
                       actor_id,attempt_id,request_hash,execution_lease_id,
                       prepared_action_id,approval_id,spec_json,spec_hash,state,
                       version,owner_token,owner_lease_expires_at,
                       output_identity_json,output_identity_hash,
                       launcher_identity_json,launcher_identity_hash,
                       launcher_release_requested_at,identity_json,
                       identity_hash,terminal_receipt_json,terminal_receipt_hash,
                       cancel_request_hash,created_at,updated_at,
                       heartbeat_at,terminal_at
                   ) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,'reserved',1,NULL,NULL,
                            NULL,NULL,NULL,NULL,NULL,NULL,NULL,NULL,NULL,NULL,?,?,NULL,NULL)""",
                (
                    execution_id, refs.workspace_id, refs.project_id, refs.task_id,
                    refs.plan_id, refs.run_id, refs.actor_id, attempt_id,
                    request_hash, verified["execution_lease_id"],
                    verified["prepared_action_id"], verified["approval_id"],
                    _json(spec_value), spec_hash, created_at, created_at,
                ),
            )
            return self._read_local_execution(self.conn.execute(
                """SELECT * FROM template_core_research_local_executions_v1
                   WHERE execution_id=?""", (execution_id,),
            ).fetchone())

    def authorize_and_reserve_local_execution(
        self,
        *,
        refs: CoreRefs,
        attempt_id: str,
        tool_id: str,
        prepared_action_id: str,
        approval_id: str,
        request_hash: str,
        spec: Mapping[str, Any],
    ) -> Mapping[str, Any]:
        """Atomically claim exact approval and persist the pre-spawn intent."""

        with _transaction_scope(
            self.conn, "research_local_execution_authorize", immediate=True,
        ):
            existing = self.conn.execute(
                """SELECT *
                   FROM template_core_research_execution_authorizations_v1
                   WHERE workspace_id=? AND request_hash=?""",
                (refs.workspace_id, request_hash),
            ).fetchone()
            if existing is None:
                authorization = self.authorize_execute_once(
                    refs=refs, tool_id=tool_id,
                    prepared_action_id=prepared_action_id,
                    approval_id=approval_id, request_hash=request_hash,
                )
            else:
                if (
                    any(
                        existing[field] != getattr(refs, field)
                        for field in refs.__dataclass_fields__
                    )
                    or existing["tool_id"] != tool_id
                    or existing["prepared_action_id"] != prepared_action_id
                    or existing["approval_id"] != approval_id
                ):
                    raise ResearchError(
                        "research.execution_authorization_conflict",
                        "execution request hash is already bound to another authority",
                    )
                # This is recovery of a durable pre-spawn reservation, not a
                # second launch authorization.  The current authority must
                # still be live before the reserved row can be handed back.
                authorization = self._read_execution_authorization(existing)
            execution = self.reserve_local_execution(
                refs=refs, attempt_id=attempt_id, request_hash=request_hash,
                authorization_receipt=authorization, spec=spec,
            )
            return {
                "authorization": authorization,
                "execution": execution,
            }

    def get_local_execution(
        self, *, refs: CoreRefs, execution_id: str,
    ) -> Mapping[str, Any] | None:
        row = self.conn.execute(
            """SELECT * FROM template_core_research_local_executions_v1
               WHERE execution_id=? AND workspace_id=? AND project_id=?
                 AND task_id=? AND plan_id=? AND run_id=? AND actor_id=?""",
            (
                execution_id, refs.workspace_id, refs.project_id, refs.task_id,
                refs.plan_id, refs.run_id, refs.actor_id,
            ),
        ).fetchone()
        return self._read_local_execution(row) if row is not None else None

    def list_expired_local_executions(
        self, *, limit: int = 100,
    ) -> tuple[Mapping[str, Any], ...]:
        """Return bounded recovery candidates without changing execution state."""

        if not isinstance(limit, int) or isinstance(limit, bool) or not 1 <= limit <= 1000:
            raise ResearchError(
                "research.local_execution_recovery_invalid",
                "local recovery scan limit is invalid",
            )
        rows = self.conn.execute(
            """SELECT * FROM template_core_research_local_executions_v1
               WHERE state IN (
                 'spawn_pending','running','cancel_requested','terminating'
               )
                 AND owner_token IS NOT NULL
                 AND owner_lease_expires_at IS NOT NULL
                 AND julianday(owner_lease_expires_at)<=julianday(?)
               ORDER BY owner_lease_expires_at,execution_id LIMIT ?""",
            (_utc_now(), limit),
        ).fetchall()
        values: list[Mapping[str, Any]] = []
        for row in rows:
            authorization = self.conn.execute(
                """SELECT *
                   FROM template_core_research_execution_authorizations_v1
                   WHERE workspace_id=? AND request_hash=?""",
                (row["workspace_id"], row["request_hash"]),
            ).fetchone()
            if authorization is None:
                raise ResearchError(
                    "research.local_execution_authorization_invalid",
                    "local recovery candidate lost its authorization",
                )
            self._verify_execution_authorization_receipt(authorization)
            values.append(self._read_local_execution(row))
        return tuple(values)

    def get_expired_local_execution_for_attempt(
        self, *, refs: CoreRefs, attempt_id: str,
    ) -> Mapping[str, Any]:
        """Read one expired local execution in the exact authenticated scope."""

        if _RESEARCH_SAFE_ID.fullmatch(attempt_id) is None:
            raise ResearchError(
                "research.local_execution_recovery_invalid",
                "local recovery attempt id is invalid",
            )
        rows = self.conn.execute(
            """SELECT * FROM template_core_research_local_executions_v1
               WHERE workspace_id=? AND project_id=? AND task_id=? AND plan_id=?
                 AND run_id=? AND actor_id=? AND attempt_id=?
                 AND state IN (
                   'spawn_pending','running','cancel_requested','terminating'
                 )
               ORDER BY execution_id LIMIT 2""",
            (
                refs.workspace_id, refs.project_id, refs.task_id, refs.plan_id,
                refs.run_id, refs.actor_id, attempt_id,
            ),
        ).fetchall()
        if not rows:
            raise ResearchError(
                "research.local_execution_not_found",
                "attempt has no open local execution in the authenticated scope",
            )
        if len(rows) != 1:
            raise ResearchError(
                "research.local_execution_recovery_conflict",
                "attempt recovery resolved more than one open local execution",
            )
        row = rows[0]
        if row["owner_token"] is None or row["owner_lease_expires_at"] is None:
            raise ResearchError(
                "research.local_execution_recovery_conflict",
                "open local execution has no reclaimable owner lease",
            )
        lease_expired = self.conn.execute(
            """SELECT CASE
                 WHEN julianday(?) IS NOT NULL
                  AND julianday(?)<=julianday(?) THEN 1 ELSE 0 END""",
            (
                row["owner_lease_expires_at"],
                row["owner_lease_expires_at"], _utc_now(),
            ),
        ).fetchone()[0]
        if lease_expired != 1:
            raise ResearchError(
                "research.local_execution_reconcile_conflict",
                "local execution owner lease is still active",
            )
        authorization = self.conn.execute(
            """SELECT *
               FROM template_core_research_execution_authorizations_v1
               WHERE workspace_id=? AND request_hash=?""",
            (row["workspace_id"], row["request_hash"]),
        ).fetchone()
        if authorization is None:
            raise ResearchError(
                "research.local_execution_authorization_invalid",
                "local recovery candidate lost its authorization",
            )
        self._verify_execution_authorization_receipt(authorization)
        return self._read_local_execution(row)

    def get_local_recovery_observation(
        self,
        *,
        refs: CoreRefs,
        execution_id: str,
        observation_id: str,
    ) -> Mapping[str, Any] | None:
        """Read one immutable recovery observation through exact Core scope."""

        row = self.conn.execute(
            """SELECT o.*
               FROM template_core_research_local_recovery_observations_v1 o
               JOIN template_core_research_local_executions_v1 e
                 ON e.execution_id=o.execution_id
               WHERE o.observation_id=? AND o.execution_id=?
                 AND e.workspace_id=? AND e.project_id=? AND e.task_id=?
                 AND e.plan_id=? AND e.run_id=? AND e.actor_id=?""",
            (
                observation_id, execution_id, refs.workspace_id,
                refs.project_id, refs.task_id, refs.plan_id, refs.run_id,
                refs.actor_id,
            ),
        ).fetchone()
        return None if row is None else dict(row)

    def record_local_recovery_observation(
        self,
        *,
        refs: CoreRefs,
        execution_id: str,
        observed_version: int,
        probe_outcome: str,
        decision: str,
        detail_code: str,
        expected_identity_hash: str | None = None,
        observed_identity_hash: str | None = None,
    ) -> Mapping[str, Any]:
        """Append one bounded, non-authoritative recovery observation."""

        if (
            not isinstance(observed_version, int)
            or isinstance(observed_version, bool)
            or observed_version < 1
            or probe_outcome not in {
                "not_released", "present", "absent", "mismatch", "unavailable",
            }
            or decision not in {"quarantined", "identity_reclaimed", "deferred"}
            or _RESEARCH_SAFE_ID.fullmatch(detail_code) is None
        ):
            raise ResearchError(
                "research.local_execution_recovery_invalid",
                "local recovery observation is invalid",
            )
        for value in (expected_identity_hash, observed_identity_hash):
            if value is not None:
                _require_lower_sha256(value, "recovery identity hash")
        identity = {
            "execution_id": execution_id,
            "observed_version": observed_version,
            "probe_outcome": probe_outcome,
            "decision": decision,
        }
        observation_id = "local_recovery_" + canonical_hash(identity)[:24]
        with _transaction_scope(
            self.conn, "research_local_recovery_observation", immediate=True,
        ):
            execution = self.conn.execute(
                """SELECT execution_id,version
                   FROM template_core_research_local_executions_v1
                   WHERE execution_id=? AND workspace_id=? AND project_id=?
                     AND task_id=? AND plan_id=? AND run_id=? AND actor_id=?""",
                (
                    execution_id, refs.workspace_id, refs.project_id,
                    refs.task_id, refs.plan_id, refs.run_id, refs.actor_id,
                ),
            ).fetchone()
            if execution is None:
                raise ResearchError(
                    "research.local_execution_not_found",
                    "local recovery observation lost its execution scope",
                )
            if observed_version > int(execution["version"]):
                raise ResearchError(
                    "research.local_execution_recovery_invalid",
                    "local recovery observation cannot claim a future version",
                )
            self.conn.execute(
                """INSERT OR IGNORE INTO
                   template_core_research_local_recovery_observations_v1(
                     observation_id,execution_id,workspace_id,observed_version,
                     probe_outcome,decision,expected_identity_hash,
                     observed_identity_hash,detail_code,created_at
                   ) VALUES(?,?,?,?,?,?,?,?,?,?)""",
                (
                    observation_id, execution_id, refs.workspace_id,
                    observed_version, probe_outcome, decision,
                    expected_identity_hash, observed_identity_hash,
                    detail_code, _utc_now(),
                ),
            )
            row = self.conn.execute(
                """SELECT * FROM
                   template_core_research_local_recovery_observations_v1
                   WHERE observation_id=?""",
                (observation_id,),
            ).fetchone()
            if row is None or any(row[field] != value for field, value in {
                "execution_id": execution_id,
                "workspace_id": refs.workspace_id,
                "observed_version": observed_version,
                "probe_outcome": probe_outcome,
                "decision": decision,
                "expected_identity_hash": expected_identity_hash,
                "observed_identity_hash": observed_identity_hash,
                "detail_code": detail_code,
            }.items()):
                raise ResearchError(
                    "research.local_execution_recovery_conflict",
                    "local recovery observation idempotency binding changed",
                )
            return dict(row)

    def claim_local_execution_spawn(
        self,
        *,
        refs: CoreRefs,
        execution_id: str,
        expected_version: int,
        owner_token: str,
        owner_lease_expires_at: str,
    ) -> Mapping[str, Any]:
        if (
            not isinstance(expected_version, int) or expected_version < 1
            or _RESEARCH_SAFE_ID.fullmatch(owner_token) is None
        ):
            raise ResearchError(
                "research.local_execution_claim_invalid",
                "local execution spawn claim is invalid",
            )
        _parse_aware_future_time(
            owner_lease_expires_at, field="owner_lease_expires_at",
        )
        with _transaction_scope(
            self.conn, "research_local_execution_claim", immediate=True,
        ):
            updated = self.conn.execute(
                """UPDATE template_core_research_local_executions_v1
                   SET state='spawn_pending',version=version+1,owner_token=?,
                       owner_lease_expires_at=?,updated_at=?
                   WHERE execution_id=? AND workspace_id=? AND project_id=?
                     AND task_id=? AND plan_id=? AND run_id=? AND actor_id=?
                     AND state='reserved' AND version=?""",
                (
                    owner_token, owner_lease_expires_at, _utc_now(), execution_id,
                    refs.workspace_id, refs.project_id, refs.task_id, refs.plan_id,
                    refs.run_id, refs.actor_id, expected_version,
                ),
            )
            if updated.rowcount != 1:
                raise ResearchError(
                    "research.local_execution_claim_conflict",
                    "local execution spawn claim lost its compare-and-swap",
                )
            return self._read_local_execution(self.conn.execute(
                """SELECT * FROM template_core_research_local_executions_v1
                   WHERE execution_id=?""", (execution_id,),
            ).fetchone())

    def bind_local_process_identity(
        self,
        *,
        refs: CoreRefs,
        execution_id: str,
        expected_version: int,
        owner_token: str,
        identity: Mapping[str, Any],
    ) -> Mapping[str, Any]:
        identity_value = json.loads(_json(identity))
        required = {
            "pid", "ppid", "pgid", "session_id", "process_start_identity",
            "argv_hash", "argv_tail_hash", "executable_path", "executable_sha256",
            "executable_device", "executable_inode", "boot_id",
        }
        if set(identity_value) != required or any(
            not isinstance(identity_value.get(field), int)
            or isinstance(identity_value.get(field), bool)
            or identity_value[field] <= 0
            for field in (
                "pid", "ppid", "pgid", "session_id",
                "executable_device", "executable_inode",
            )
        ):
            raise ResearchError(
                "research.local_process_identity_invalid",
                "local process identity schema is invalid",
            )
        for field in ("argv_hash", "argv_tail_hash", "executable_sha256"):
            _require_lower_sha256(str(identity_value[field]), field)
        if (
            not isinstance(identity_value.get("process_start_identity"), str)
            or not identity_value["process_start_identity"]
            or not isinstance(identity_value.get("executable_path"), str)
            or not identity_value["executable_path"].startswith("/")
            or re.fullmatch(
                r"[0-9a-f-]{16,64}", str(identity_value.get("boot_id") or "")
            ) is None
        ):
            raise ResearchError(
                "research.local_process_identity_invalid",
                "local process identity fields are invalid",
            )
        identity_hash = canonical_hash(identity_value)
        with _transaction_scope(
            self.conn, "research_local_execution_bind", immediate=True,
        ):
            row = self.conn.execute(
                """SELECT * FROM template_core_research_local_executions_v1
                   WHERE execution_id=? AND workspace_id=? AND project_id=?
                     AND task_id=? AND plan_id=? AND run_id=? AND actor_id=?""",
                (
                    execution_id, refs.workspace_id, refs.project_id, refs.task_id,
                    refs.plan_id, refs.run_id, refs.actor_id,
                ),
            ).fetchone()
            if row is None:
                raise ResearchError(
                    "research.local_execution_not_found",
                    "local execution is not present in the bound Core scope",
                )
            stored = self._read_local_execution(row)
            expected_argv_hash = str(stored["spec"].get("argv_hash") or "")
            expected_runtime_argv_hash = str(
                stored["spec"].get("runtime_argv_hash")
                or expected_argv_hash
            )
            expected_argv_tail_hash = str(
                stored["spec"].get("argv_tail_hash") or ""
            )
            expected_executable_sha256 = str(
                stored["spec"].get("executable_sha256") or ""
            )
            if (
                identity_value["argv_hash"] not in {
                    expected_argv_hash, expected_runtime_argv_hash,
                }
                or identity_value["argv_tail_hash"] != expected_argv_tail_hash
                or identity_value["executable_sha256"]
                != expected_executable_sha256
                or identity_value["executable_path"]
                != stored["spec"].get("executable_path")
                or identity_value["executable_device"]
                != stored["spec"].get("executable_device")
                or identity_value["executable_inode"]
                != stored["spec"].get("executable_inode")
            ):
                raise ResearchError(
                    "research.local_process_identity_mismatch",
                    "kernel process identity does not bind the approved spec",
                )
            updated = self.conn.execute(
                """UPDATE template_core_research_local_executions_v1
                   SET state='running',version=version+1,identity_json=?,
                       identity_hash=?,heartbeat_at=?,updated_at=?
                   WHERE execution_id=? AND state='spawn_pending' AND version=?
                     AND owner_token=? AND launcher_identity_json IS NOT NULL
                     AND launcher_release_requested_at IS NOT NULL
                     AND julianday(owner_lease_expires_at)>julianday(?)""",
                (
                    _json(identity_value), identity_hash, _utc_now(), _utc_now(),
                    execution_id, expected_version, owner_token, _utc_now(),
                ),
            )
            if updated.rowcount != 1:
                raise ResearchError(
                    "research.local_execution_bind_conflict",
                    "local process identity bind lost its compare-and-swap",
                )
            return self._read_local_execution(self.conn.execute(
                """SELECT * FROM template_core_research_local_executions_v1
                   WHERE execution_id=?""", (execution_id,),
            ).fetchone())

    def bind_local_output_identity(
        self,
        *,
        refs: CoreRefs,
        execution_id: str,
        expected_version: int,
        owner_token: str,
        output_identity: Mapping[str, Any],
    ) -> Mapping[str, Any]:
        identity_value = json.loads(_json(output_identity))
        if set(identity_value) != {"device", "inode", "stdout", "stderr"}:
            raise ResearchError(
                "research.local_output_identity_invalid",
                "local output identity schema is invalid",
            )
        for candidate, fields in (
            (identity_value, ("device", "inode")),
            (identity_value.get("stdout"), ("device", "inode", "mode", "nlink")),
            (identity_value.get("stderr"), ("device", "inode", "mode", "nlink")),
        ):
            if not isinstance(candidate, Mapping) or any(
                not isinstance(candidate.get(field), int)
                or isinstance(candidate.get(field), bool)
                or candidate[field] <= 0
                for field in fields
            ):
                raise ResearchError(
                    "research.local_output_identity_invalid",
                    "local output filesystem identity is invalid",
                )
        with _transaction_scope(
            self.conn, "research_local_output_bind", immediate=True,
        ):
            updated = self.conn.execute(
                """UPDATE template_core_research_local_executions_v1
                   SET version=version+1,output_identity_json=?,
                       output_identity_hash=?,heartbeat_at=?,updated_at=?
                   WHERE execution_id=? AND workspace_id=? AND project_id=?
                     AND task_id=? AND plan_id=? AND run_id=? AND actor_id=?
                     AND state='spawn_pending' AND version=? AND owner_token=?
                     AND output_identity_json IS NULL
                     AND launcher_identity_json IS NULL AND identity_json IS NULL
                     AND julianday(owner_lease_expires_at)>julianday(?)""",
                (
                    _json(identity_value), canonical_hash(identity_value),
                    _utc_now(), _utc_now(), execution_id, refs.workspace_id,
                    refs.project_id, refs.task_id, refs.plan_id, refs.run_id,
                    refs.actor_id, expected_version, owner_token, _utc_now(),
                ),
            )
            if updated.rowcount != 1:
                raise ResearchError(
                    "research.local_output_bind_conflict",
                    "local output identity bind lost its compare-and-swap",
                )
            return self._read_local_execution(self.conn.execute(
                """SELECT * FROM template_core_research_local_executions_v1
                   WHERE execution_id=?""", (execution_id,),
            ).fetchone())

    def bind_local_launcher_identity(
        self,
        *,
        refs: CoreRefs,
        execution_id: str,
        expected_version: int,
        owner_token: str,
        identity: Mapping[str, Any],
    ) -> Mapping[str, Any]:
        """Persist the blocked launcher identity before releasing user code."""

        identity_value = json.loads(_json(identity))
        required = {
            "pid", "ppid", "pgid", "session_id", "process_start_identity",
            "argv_hash", "argv_tail_hash", "executable_path", "executable_sha256",
            "executable_device", "executable_inode", "boot_id",
        }
        if set(identity_value) != required:
            raise ResearchError(
                "research.local_process_identity_invalid",
                "local launcher identity schema is invalid",
            )
        if (
            any(
                not isinstance(identity_value.get(field), int)
                or isinstance(identity_value.get(field), bool)
                or identity_value[field] <= 0
                for field in (
                    "pid", "ppid", "pgid", "session_id",
                    "executable_device", "executable_inode",
                )
            )
            or any(
                re.fullmatch(r"[0-9a-f]{64}", str(identity_value.get(field) or ""))
                is None
                for field in (
                    "argv_hash", "argv_tail_hash", "executable_sha256",
                )
            )
            or re.fullmatch(
                r"[0-9a-f-]{16,64}", str(identity_value.get("boot_id") or "")
            ) is None
            or not isinstance(identity_value.get("process_start_identity"), str)
            or not identity_value["process_start_identity"]
            or not isinstance(identity_value.get("executable_path"), str)
            or not identity_value["executable_path"].startswith("/")
        ):
            raise ResearchError(
                "research.local_process_identity_invalid",
                "local launcher identity fields are invalid",
            )
        identity_hash = canonical_hash(identity_value)
        with _transaction_scope(
            self.conn, "research_local_launcher_bind", immediate=True,
        ):
            updated = self.conn.execute(
                """UPDATE template_core_research_local_executions_v1
                   SET version=version+1,launcher_identity_json=?,
                       launcher_identity_hash=?,heartbeat_at=?,updated_at=?
                   WHERE execution_id=? AND workspace_id=? AND project_id=?
                     AND task_id=? AND plan_id=? AND run_id=? AND actor_id=?
                     AND state='spawn_pending' AND version=? AND owner_token=?
                     AND output_identity_json IS NOT NULL
                     AND launcher_identity_json IS NULL
                     AND julianday(owner_lease_expires_at)>julianday(?)""",
                (
                    _json(identity_value), identity_hash, _utc_now(), _utc_now(),
                    execution_id, refs.workspace_id, refs.project_id,
                    refs.task_id, refs.plan_id, refs.run_id, refs.actor_id,
                    expected_version, owner_token, _utc_now(),
                ),
            )
            if updated.rowcount != 1:
                raise ResearchError(
                    "research.local_execution_bind_conflict",
                    "local launcher identity bind lost its compare-and-swap",
                )
            return self._read_local_execution(self.conn.execute(
                """SELECT * FROM template_core_research_local_executions_v1
                   WHERE execution_id=?""", (execution_id,),
            ).fetchone())

    def mark_local_launcher_release_intent(
        self,
        *,
        refs: CoreRefs,
        execution_id: str,
        expected_version: int,
        owner_token: str,
    ) -> Mapping[str, Any]:
        """Persist the possible-side-effect boundary before releasing the pipe."""

        released_at = _utc_now()
        with _transaction_scope(
            self.conn, "research_local_launcher_release_intent", immediate=True,
        ):
            updated = self.conn.execute(
                """UPDATE template_core_research_local_executions_v1
                   SET version=version+1,launcher_release_requested_at=?,
                       heartbeat_at=?,updated_at=?
                   WHERE execution_id=? AND workspace_id=? AND project_id=?
                     AND task_id=? AND plan_id=? AND run_id=? AND actor_id=?
                     AND state='spawn_pending' AND version=? AND owner_token=?
                     AND launcher_identity_json IS NOT NULL
                     AND launcher_release_requested_at IS NULL
                     AND identity_json IS NULL
                     AND julianday(owner_lease_expires_at)>julianday(?)""",
                (
                    released_at, released_at, released_at, execution_id,
                    refs.workspace_id, refs.project_id, refs.task_id, refs.plan_id,
                    refs.run_id, refs.actor_id, expected_version, owner_token,
                    released_at,
                ),
            )
            if updated.rowcount != 1:
                raise ResearchError(
                    "research.local_execution_release_conflict",
                    "local launcher release intent lost its compare-and-swap",
                )
            return self._read_local_execution(self.conn.execute(
                """SELECT * FROM template_core_research_local_executions_v1
                   WHERE execution_id=?""", (execution_id,),
            ).fetchone())

    def bind_local_supervisor_authority(
        self,
        *,
        refs: CoreRefs,
        execution_id: str,
        expected_version: int,
        owner_token: str,
        supervisor_id: str,
        supervisor_epoch: str,
        key_id: str,
        key_fingerprint_sha256: str,
        capability_hash: str,
    ) -> Mapping[str, Any]:
        """Immutably bind a separately keyed supervisor before launch release."""

        if (
            any(
                _RESEARCH_SAFE_ID.fullmatch(value) is None
                for value in (
                    supervisor_id, supervisor_epoch, key_id, owner_token,
                )
            )
            or re.fullmatch(r"[0-9a-f]{64}", key_fingerprint_sha256) is None
            or re.fullmatch(r"[0-9a-f]{64}", capability_hash) is None
            or key_id == getattr(self.issuer, "key_id", None)
            or key_fingerprint_sha256
            == getattr(self.issuer, "public_key_fingerprint", None)
        ):
            raise ResearchError(
                "research.local_supervisor_binding_invalid",
                "local supervisor binding requires an independent key epoch",
            )
        with _transaction_scope(
            self.conn, "research_local_supervisor_binding", immediate=True,
        ):
            execution = self.conn.execute(
                """SELECT version FROM template_core_research_local_executions_v1
                   WHERE execution_id=? AND workspace_id=? AND project_id=?
                     AND task_id=? AND plan_id=? AND run_id=? AND actor_id=?
                     AND state='spawn_pending' AND version=? AND owner_token=?
                     AND launcher_identity_json IS NOT NULL
                     AND launcher_release_requested_at IS NULL
                     AND julianday(owner_lease_expires_at)>julianday(?)""",
                (
                    execution_id, refs.workspace_id, refs.project_id,
                    refs.task_id, refs.plan_id, refs.run_id, refs.actor_id,
                    expected_version, owner_token, _utc_now(),
                ),
            ).fetchone()
            if execution is None:
                raise ResearchError(
                    "research.local_supervisor_binding_conflict",
                    "local supervisor binding lost its pre-release compare-and-swap",
                )
            expected_binding = {
                "execution_id": execution_id,
                "workspace_id": refs.workspace_id,
                "supervisor_id": supervisor_id,
                "supervisor_epoch": supervisor_epoch,
                "key_id": key_id,
                "key_fingerprint_sha256": key_fingerprint_sha256,
                "capability_hash": capability_hash,
                "bound_execution_version": expected_version,
            }
            existing = self.conn.execute(
                """SELECT *
                   FROM template_core_research_local_supervisor_bindings_v1
                   WHERE execution_id=?""",
                (execution_id,),
            ).fetchone()
            if existing is not None:
                existing_value = dict(existing)
                if all(
                    existing_value.get(field) == expected
                    for field, expected in expected_binding.items()
                ):
                    return existing_value
                raise ResearchError(
                    "research.local_supervisor_binding_conflict",
                    "local supervisor binding already exists with different authority",
                )
            self.conn.execute(
                """INSERT INTO template_core_research_local_supervisor_bindings_v1(
                       execution_id,workspace_id,supervisor_id,supervisor_epoch,
                       key_id,key_fingerprint_sha256,capability_hash,
                       bound_execution_version,bound_at
                   ) VALUES(?,?,?,?,?,?,?,?,?)""",
                (
                    execution_id, refs.workspace_id, supervisor_id,
                    supervisor_epoch, key_id, key_fingerprint_sha256,
                    capability_hash, expected_version, _utc_now(),
                ),
            )
            return dict(self.conn.execute(
                """SELECT *
                   FROM template_core_research_local_supervisor_bindings_v1
                   WHERE execution_id=?""",
                (execution_id,),
            ).fetchone())

    def request_local_execution_cancel(
        self,
        *,
        refs: CoreRefs,
        execution_id: str,
        expected_version: int,
        cancel_request_hash: str,
    ) -> Mapping[str, Any]:
        _require_lower_sha256(cancel_request_hash, "cancel request hash")
        with _transaction_scope(
            self.conn, "research_local_execution_cancel", immediate=True,
        ):
            updated = self.conn.execute(
                """UPDATE template_core_research_local_executions_v1
                   SET state='cancel_requested',version=version+1,
                       cancel_request_hash=?,updated_at=?
                   WHERE execution_id=? AND workspace_id=? AND project_id=?
                     AND task_id=? AND plan_id=? AND run_id=? AND actor_id=?
                     AND state IN ('running','unknown') AND version=?""",
                (
                    cancel_request_hash, _utc_now(), execution_id,
                    refs.workspace_id, refs.project_id, refs.task_id, refs.plan_id,
                    refs.run_id, refs.actor_id, expected_version,
                ),
            )
            if updated.rowcount != 1:
                raise ResearchError(
                    "research.local_execution_cancel_conflict",
                    "local cancel intent lost its compare-and-swap",
                )
            return self._read_local_execution(self.conn.execute(
                """SELECT * FROM template_core_research_local_executions_v1
                   WHERE execution_id=?""", (execution_id,),
            ).fetchone())

    def get_open_local_execution_for_attempt(
        self, *, refs: CoreRefs, attempt_id: str,
    ) -> Mapping[str, Any]:
        """Resolve one cancellable local execution and its domain Attempt."""

        if _RESEARCH_SAFE_ID.fullmatch(attempt_id) is None:
            raise ResearchError(
                "research.local_execution_cancel_invalid",
                "local cancel attempt id is invalid",
            )
        attempt_row = self.conn.execute(
            """SELECT *
               FROM template_domain_records_v1
               WHERE workspace_id=? AND project_id=?
                 AND namespace='research_lab' AND kind='job_attempt'
                 AND record_id=?""",
            (refs.workspace_id, refs.project_id, attempt_id),
        ).fetchone()
        if attempt_row is None:
            raise ResearchError(
                "research.local_execution_not_found",
                "attempt is outside the authenticated Core project",
            )
        try:
            self._validate_domain_record_history_v1(attempt_row)
            attempt = _verified_stored_record(attempt_row)
        except (TypeError, ValueError, json.JSONDecodeError) as exc:
            raise ResearchError(
                "research.local_execution_integrity_invalid",
                "local cancel Attempt failed Core integrity readback",
            ) from exc
        if (
            attempt.get("job_attempt_id") != attempt_id
            or attempt.get("executor") != "local"
            or attempt.get("state") not in {
                "running", "disconnected", "reconciling", "remote_unknown",
            }
            or any(
                attempt.get(field) != expected
                for field, expected in {
                    "workspace_id": refs.workspace_id,
                    "project_id": refs.project_id,
                    "task_id": refs.task_id,
                    "run_id": refs.run_id,
                }.items()
            )
        ):
            raise ResearchError(
                "research.local_execution_cancel_conflict",
                "Attempt is not an open local execution in the authenticated scope",
            )
        rows = self.conn.execute(
            """SELECT * FROM template_core_research_local_executions_v1
               WHERE workspace_id=? AND project_id=? AND task_id=? AND plan_id=?
                 AND run_id=? AND actor_id=? AND attempt_id=?
                 AND state IN ('running','unknown')
               ORDER BY execution_id LIMIT 2""",
            (
                refs.workspace_id, refs.project_id, refs.task_id, refs.plan_id,
                refs.run_id, refs.actor_id, attempt_id,
            ),
        ).fetchall()
        if not rows:
            raise ResearchError(
                "research.local_execution_cancel_conflict",
                "Attempt has no cancellable local execution",
            )
        if len(rows) != 1:
            raise ResearchError(
                "research.local_execution_cancel_conflict",
                "Attempt resolved more than one cancellable local execution",
            )
        execution = self._read_local_execution(rows[0])
        authorization = self.conn.execute(
            """SELECT *
               FROM template_core_research_execution_authorizations_v1
               WHERE workspace_id=? AND request_hash=?""",
            (refs.workspace_id, execution["request_hash"]),
        ).fetchone()
        if (
            authorization is None
            or authorization["tool_id"] != "research_lab.tool.local_execute"
            or authorization["prepared_action_id"]
            != execution["prepared_action_id"]
            or authorization["approval_id"] != execution["approval_id"]
            or authorization["execution_lease_id"]
            != execution["execution_lease_id"]
            or any(
                authorization[field] != getattr(refs, field)
                for field in refs.__dataclass_fields__
            )
        ):
            raise ResearchError(
                "research.local_execution_authorization_invalid",
                "cancellable local execution lost its exact launch authority",
            )
        self._verify_execution_authorization_receipt(authorization)
        return execution

    @staticmethod
    def local_cancel_request_hash(*, refs: CoreRefs, attempt_id: str) -> str:
        return canonical_hash({
            "schema_version": "research.local-cancel-intent/v1",
            "operation": "attempts/cancel",
            "tool_id": "research_lab.tool.local_cancel_intent",
            **{
                field: getattr(refs, field)
                for field in refs.__dataclass_fields__
            },
            "attempt_id": attempt_id,
        })

    def authorize_and_request_local_execution_cancel(
        self,
        *,
        refs: CoreRefs,
        attempt_id: str,
        prepared_action_id: str,
        approval_id: str,
    ) -> Mapping[str, Any]:
        """Authorize and persist one cancel intent without dispatching a signal."""

        tool_id = "research_lab.tool.local_cancel_intent"
        cancel_request_hash = self.local_cancel_request_hash(
            refs=refs, attempt_id=attempt_id,
        )
        with _transaction_scope(
            self.conn, "research_local_execution_cancel_authorize", immediate=True,
        ):
            execution = self.get_open_local_execution_for_attempt(
                refs=refs, attempt_id=attempt_id,
            )
            authorization = self.authorize_cancel_once(
                refs=refs,
                prepared_action_id=prepared_action_id,
                approval_id=approval_id,
                request_hash=cancel_request_hash,
            )
            cancelled = self.request_local_execution_cancel(
                refs=refs, execution_id=str(execution["execution_id"]),
                expected_version=int(execution["version"]),
                cancel_request_hash=cancel_request_hash,
            )
            provider_side_effect_id = (
                "local_cancel_" + cancel_request_hash[:24]
            )
            result_summary = (
                "Core local cancel intent recorded; no signal was dispatched"
            )
            self.finalize_execution_authorization(
                refs=refs,
                execution_lease_id=str(
                    authorization["payload"]["execution_lease_id"]
                ),
                request_hash=cancel_request_hash,
                outcome="completed",
                provider_side_effect_id=provider_side_effect_id,
                result_summary=result_summary,
            )
            return {
                "execution": cancelled,
                "authorization": authorization,
                "cancel_request_hash": cancel_request_hash,
                "provider_side_effect_id": provider_side_effect_id,
                "result_summary": result_summary,
            }

    def verify_local_execution_cancel_intent(
        self,
        *,
        refs: CoreRefs,
        attempt_id: str,
        execution_id: str,
        intent_version: int,
        cancel_request_hash: str,
        prepared_action_id: str,
        approval_id: str,
        authorization_receipt_hash: str,
    ) -> Mapping[str, Any]:
        """Verify immutable cancel authority after supervision advances state."""

        if cancel_request_hash != self.local_cancel_request_hash(
            refs=refs, attempt_id=attempt_id,
        ):
            raise ResearchError(
                "research.local_execution_cancel_integrity_invalid",
                "local cancel hash changed from its Core-derived intent",
            )
        execution = self.get_local_execution(
            refs=refs, execution_id=execution_id,
        )
        authorization = self.conn.execute(
            """SELECT *
               FROM template_core_research_execution_authorizations_v1
               WHERE workspace_id=? AND request_hash=?""",
            (refs.workspace_id, cancel_request_hash),
        ).fetchone()
        if (
            execution is None
            or execution.get("attempt_id") != attempt_id
            or execution.get("cancel_request_hash") != cancel_request_hash
            or not isinstance(intent_version, int)
            or isinstance(intent_version, bool)
            or execution.get("version", 0) < intent_version
            or execution.get("state") not in {
                "cancel_requested", "terminating", "completed", "failed",
                "cancelled", "timed_out",
            }
            or authorization is None
            or authorization["tool_id"]
            != "research_lab.tool.local_cancel_intent"
            or authorization["prepared_action_id"] != prepared_action_id
            or authorization["approval_id"] != approval_id
            or any(
                authorization[field] != getattr(refs, field)
                for field in refs.__dataclass_fields__
            )
        ):
            raise ResearchError(
                "research.local_execution_cancel_integrity_invalid",
                "local cancel intent no longer binds durable Core authority",
            )
        receipt = self._verify_execution_authorization_receipt(authorization)
        if receipt.get("receipt_hash") != authorization_receipt_hash:
            raise ResearchError(
                "research.local_execution_cancel_integrity_invalid",
                "local cancel authorization receipt changed",
            )
        lease = self.conn.execute(
            """SELECT status,completed_at,failure_reason
               FROM prepared_action_execution_leases
               WHERE lease_id=? AND action_id=?""",
            (
                authorization["execution_lease_id"], prepared_action_id,
            ),
        ).fetchone()
        action = self.conn.execute(
            """SELECT status,consumed_at,provider_side_effect_id,result_summary
               FROM prepared_actions WHERE action_id=?""",
            (prepared_action_id,),
        ).fetchone()
        expected_provider = "local_cancel_" + cancel_request_hash[:24]
        if (
            lease is None
            or lease["status"] != "completed"
            or lease["completed_at"] is None
            or lease["failure_reason"] is not None
            or action is None
            or action["status"] != "consumed"
            or action["consumed_at"] is None
            or action["provider_side_effect_id"] != expected_provider
            or action["result_summary"]
            != "Core local cancel intent recorded; no signal was dispatched"
        ):
            raise ResearchError(
                "research.local_execution_cancel_integrity_invalid",
                "local cancel PreparedAction closure changed",
            )
        return execution

    def claim_local_execution_cancel(
        self,
        *,
        refs: CoreRefs,
        execution_id: str,
        expected_version: int,
        owner_token: str,
    ) -> Mapping[str, Any]:
        """Let the bound supervisor consume one durable cancel intent."""

        with _transaction_scope(
            self.conn, "research_local_execution_cancel_claim", immediate=True,
        ):
            updated = self.conn.execute(
                """UPDATE template_core_research_local_executions_v1
                   SET state='terminating',version=version+1,updated_at=?
                   WHERE execution_id=? AND workspace_id=? AND project_id=?
                     AND task_id=? AND plan_id=? AND run_id=? AND actor_id=?
                     AND state='cancel_requested' AND version=? AND owner_token=?
                     AND cancel_request_hash IS NOT NULL
                     AND julianday(owner_lease_expires_at)>julianday(?)""",
                (
                    _utc_now(), execution_id, refs.workspace_id, refs.project_id,
                    refs.task_id, refs.plan_id, refs.run_id, refs.actor_id,
                    expected_version, owner_token, _utc_now(),
                ),
            )
            if updated.rowcount != 1:
                raise ResearchError(
                    "research.local_execution_cancel_claim_conflict",
                    "local cancel claim lost its compare-and-swap",
                )
            return self._read_local_execution(self.conn.execute(
                """SELECT * FROM template_core_research_local_executions_v1
                   WHERE execution_id=?""", (execution_id,),
            ).fetchone())

    def reclaim_local_execution_owner(
        self,
        *,
        refs: CoreRefs,
        execution_id: str,
        expected_version: int,
        owner_token: str,
        owner_lease_expires_at: str,
        observed_identity: Mapping[str, Any],
    ) -> Mapping[str, Any]:
        """Reclaim an expired running supervisor lease after exact adoption."""

        if _RESEARCH_SAFE_ID.fullmatch(owner_token) is None:
            raise ResearchError(
                "research.local_execution_claim_invalid",
                "local recovery owner token is invalid",
            )
        _parse_aware_future_time(
            owner_lease_expires_at, field="owner_lease_expires_at",
        )
        observed_value = json.loads(_json(observed_identity))
        with _transaction_scope(
            self.conn, "research_local_execution_reclaim", immediate=True,
        ):
            row = self.conn.execute(
                """SELECT * FROM template_core_research_local_executions_v1
                   WHERE execution_id=? AND workspace_id=? AND project_id=?
                     AND task_id=? AND plan_id=? AND run_id=? AND actor_id=?""",
                (
                    execution_id, refs.workspace_id, refs.project_id,
                    refs.task_id, refs.plan_id, refs.run_id, refs.actor_id,
                ),
            ).fetchone()
            stored = self._read_local_execution(row) if row is not None else None
            stored_identity = None if stored is None else stored.get("identity")
            stable_fields = {
                "pid", "pgid", "session_id", "process_start_identity",
                "argv_hash", "argv_tail_hash", "executable_path",
                "executable_sha256", "executable_device", "executable_inode",
                "boot_id",
            }
            if (
                not isinstance(stored_identity, Mapping)
                or set(observed_value) != set(stored_identity)
                or any(
                    observed_value.get(field) != stored_identity.get(field)
                    for field in stable_fields
                )
                or not isinstance(observed_value.get("ppid"), int)
                or isinstance(observed_value.get("ppid"), bool)
                or observed_value["ppid"] <= 0
            ):
                raise ResearchError(
                    "research.local_execution_reclaim_conflict",
                    "local recovery claim lost its identity-fenced compare-and-swap",
                )
            updated = self.conn.execute(
                """UPDATE template_core_research_local_executions_v1
                   SET version=version+1,owner_token=?,
                       owner_lease_expires_at=?,heartbeat_at=?,updated_at=?
                   WHERE execution_id=? AND workspace_id=? AND project_id=?
                     AND task_id=? AND plan_id=? AND run_id=? AND actor_id=?
                     AND state IN ('running','cancel_requested','terminating')
                     AND version=?
                     AND identity_hash=?
                     AND julianday(owner_lease_expires_at)<=julianday(?)""",
                (
                    owner_token, owner_lease_expires_at, _utc_now(), _utc_now(),
                    execution_id, refs.workspace_id, refs.project_id,
                    refs.task_id, refs.plan_id, refs.run_id, refs.actor_id,
                    expected_version, stored["identity_hash"],
                    _utc_now(),
                ),
            )
            if updated.rowcount != 1:
                raise ResearchError(
                    "research.local_execution_reclaim_conflict",
                    "local recovery claim lost its identity-fenced compare-and-swap",
                )
            observation = self.record_local_recovery_observation(
                refs=refs, execution_id=execution_id,
                observed_version=expected_version, probe_outcome="present",
                decision="identity_reclaimed",
                detail_code="exact_target_reclaimed_supervision_deferred",
                expected_identity_hash=stored["identity_hash"],
                observed_identity_hash=canonical_hash(observed_value),
            )
            execution = self._read_local_execution(self.conn.execute(
                """SELECT * FROM template_core_research_local_executions_v1
                   WHERE execution_id=?""", (execution_id,),
            ).fetchone())
            return {**execution, "recovery_observation": observation}

    def heartbeat_local_execution_owner(
        self,
        *,
        refs: CoreRefs,
        execution_id: str,
        expected_version: int,
        owner_token: str,
        owner_lease_expires_at: str,
        observed_identity: Mapping[str, Any],
    ) -> Mapping[str, Any]:
        """Extend a live supervisor lease after exact stable-identity readback."""

        if _RESEARCH_SAFE_ID.fullmatch(owner_token) is None:
            raise ResearchError(
                "research.local_execution_claim_invalid",
                "local heartbeat owner token is invalid",
            )
        _parse_aware_future_time(
            owner_lease_expires_at, field="owner_lease_expires_at",
        )
        observed_value = json.loads(_json(observed_identity))
        with _transaction_scope(
            self.conn, "research_local_execution_heartbeat", immediate=True,
        ):
            row = self.conn.execute(
                """SELECT * FROM template_core_research_local_executions_v1
                   WHERE execution_id=? AND workspace_id=? AND project_id=?
                     AND task_id=? AND plan_id=? AND run_id=? AND actor_id=?""",
                (
                    execution_id, refs.workspace_id, refs.project_id,
                    refs.task_id, refs.plan_id, refs.run_id, refs.actor_id,
                ),
            ).fetchone()
            stored = self._read_local_execution(row) if row is not None else None
            stored_identity = None if stored is None else stored.get("identity")
            stable_fields = set(stored_identity or {}) - {"ppid"}
            if (
                not isinstance(stored_identity, Mapping)
                or set(observed_value) != set(stored_identity)
                or any(
                    observed_value.get(field) != stored_identity.get(field)
                    for field in stable_fields
                )
                or not isinstance(observed_value.get("ppid"), int)
                or isinstance(observed_value.get("ppid"), bool)
                or observed_value["ppid"] <= 0
            ):
                raise ResearchError(
                    "research.local_execution_heartbeat_conflict",
                    "local heartbeat identity does not match the durable target",
                )
            now = _utc_now()
            updated = self.conn.execute(
                """UPDATE template_core_research_local_executions_v1
                   SET version=version+1,owner_lease_expires_at=?,
                       heartbeat_at=?,updated_at=?
                   WHERE execution_id=? AND workspace_id=? AND project_id=?
                     AND task_id=? AND plan_id=? AND run_id=? AND actor_id=?
                     AND state IN ('running','cancel_requested','terminating')
                     AND version=? AND owner_token=? AND identity_hash=?
                     AND julianday(owner_lease_expires_at)>julianday(?)""",
                (
                    owner_lease_expires_at, now, now, execution_id,
                    refs.workspace_id, refs.project_id, refs.task_id,
                    refs.plan_id, refs.run_id, refs.actor_id, expected_version,
                    owner_token, stored["identity_hash"], now,
                ),
            )
            if updated.rowcount != 1:
                raise ResearchError(
                    "research.local_execution_heartbeat_conflict",
                    "local heartbeat lost its identity-fenced compare-and-swap",
                )
            return self._read_local_execution(self.conn.execute(
                """SELECT * FROM template_core_research_local_executions_v1
                   WHERE execution_id=?""", (execution_id,),
            ).fetchone())

    def quarantine_expired_local_spawn(
        self,
        *,
        refs: CoreRefs,
        execution_id: str,
        expected_version: int,
    ) -> Mapping[str, Any]:
        """Close an expired launch that never crossed the release boundary."""

        with _transaction_scope(
            self.conn, "research_local_execution_quarantine", immediate=True,
        ):
            row = self.conn.execute(
                """SELECT * FROM template_core_research_local_executions_v1
                   WHERE execution_id=? AND workspace_id=? AND project_id=?
                     AND task_id=? AND plan_id=? AND run_id=? AND actor_id=?""",
                (
                    execution_id, refs.workspace_id, refs.project_id,
                    refs.task_id, refs.plan_id, refs.run_id, refs.actor_id,
                ),
            ).fetchone()
            if row is None:
                raise ResearchError(
                    "research.local_execution_not_found",
                    "local execution is not present in the bound Core scope",
                )
            terminal_receipt = {
                "execution_id": execution_id,
                "execution_version": expected_version + 1,
                "request_hash": row["request_hash"],
                "state": "failed",
                "provider_side_effect_id": "local_prelauncher_crash_" + execution_id,
                "result_summary": "local launcher pipe closed before release intent",
            }
            updated = self.conn.execute(
                """UPDATE template_core_research_local_executions_v1
                   SET state='failed',version=version+1,owner_token=NULL,
                       owner_lease_expires_at=NULL,updated_at=?,terminal_at=?,
                       terminal_receipt_json=?,terminal_receipt_hash=?
                   WHERE execution_id=? AND workspace_id=? AND project_id=?
                     AND task_id=? AND plan_id=? AND run_id=? AND actor_id=?
                     AND state='spawn_pending' AND version=?
                     AND identity_json IS NULL
                     AND launcher_release_requested_at IS NULL
                     AND julianday(owner_lease_expires_at)<=julianday(?)""",
                (
                    _utc_now(), _utc_now(), _json(terminal_receipt),
                    canonical_hash(terminal_receipt), execution_id,
                    refs.workspace_id, refs.project_id,
                    refs.task_id, refs.plan_id, refs.run_id, refs.actor_id,
                    expected_version, _utc_now(),
                ),
            )
            if updated.rowcount != 1:
                raise ResearchError(
                    "research.local_execution_quarantine_conflict",
                    "expired pre-launcher crash closure lost its compare-and-swap",
                )
            recovery_observation = self.record_local_recovery_observation(
                refs=refs, execution_id=execution_id,
                observed_version=expected_version,
                probe_outcome="not_released", decision="quarantined",
                detail_code="pre_release_lease_expired",
            )
            self.finalize_execution_authorization(
                refs=refs, execution_lease_id=row["execution_lease_id"],
                request_hash=row["request_hash"], outcome="failed",
                provider_side_effect_id=terminal_receipt["provider_side_effect_id"],
                result_summary=terminal_receipt["result_summary"],
            )
            execution = self._read_local_execution(self.conn.execute(
                """SELECT * FROM template_core_research_local_executions_v1
                   WHERE execution_id=?""", (execution_id,),
            ).fetchone())
            return {**execution, "recovery_observation": recovery_observation}

    def reclaim_expired_local_spawn_owner(
        self,
        *,
        refs: CoreRefs,
        execution_id: str,
        expected_version: int,
        owner_token: str,
        owner_lease_expires_at: str,
        observed_identity: Mapping[str, Any],
    ) -> Mapping[str, Any]:
        """Reclaim a launcher-bound pre-target crash using stable PID identity."""

        if _RESEARCH_SAFE_ID.fullmatch(owner_token) is None:
            raise ResearchError(
                "research.local_execution_claim_invalid",
                "local spawn recovery owner token is invalid",
            )
        _parse_aware_future_time(owner_lease_expires_at, field="owner_lease_expires_at")
        observed = json.loads(_json(observed_identity))
        stable_fields = {
            "pid", "pgid", "session_id", "process_start_identity", "boot_id",
        }
        with _transaction_scope(
            self.conn, "research_local_spawn_reclaim", immediate=True,
        ):
            row = self.conn.execute(
                """SELECT * FROM template_core_research_local_executions_v1
                   WHERE execution_id=? AND workspace_id=? AND project_id=?
                     AND task_id=? AND plan_id=? AND run_id=? AND actor_id=?""",
                (
                    execution_id, refs.workspace_id, refs.project_id,
                    refs.task_id, refs.plan_id, refs.run_id, refs.actor_id,
                ),
            ).fetchone()
            value = self._read_local_execution(row) if row is not None else None
            launcher = None if value is None else value.get("launcher_identity")
            if (
                not isinstance(launcher, Mapping)
                or any(observed.get(field) != launcher.get(field) for field in stable_fields)
            ):
                raise ResearchError(
                    "research.local_execution_reclaim_conflict",
                    "local spawn recovery identity does not match the durable launcher",
                )
            updated = self.conn.execute(
                """UPDATE template_core_research_local_executions_v1
                   SET version=version+1,owner_token=?,owner_lease_expires_at=?,
                       heartbeat_at=?,updated_at=?
                   WHERE execution_id=? AND state='spawn_pending' AND version=?
                     AND julianday(owner_lease_expires_at)<=julianday(?)""",
                (
                    owner_token, owner_lease_expires_at, _utc_now(), _utc_now(),
                    execution_id, expected_version, _utc_now(),
                ),
            )
            if updated.rowcount != 1:
                raise ResearchError(
                    "research.local_execution_reclaim_conflict",
                    "local spawn recovery claim lost its compare-and-swap",
                )
            return self._read_local_execution(self.conn.execute(
                """SELECT * FROM template_core_research_local_executions_v1
                   WHERE execution_id=?""", (execution_id,),
            ).fetchone())

    def reclaim_and_bind_expired_local_spawn_target(
        self,
        *,
        refs: CoreRefs,
        execution_id: str,
        expected_version: int,
        owner_token: str,
        owner_lease_expires_at: str,
        observed_identity: Mapping[str, Any],
    ) -> Mapping[str, Any]:
        """Atomically reclaim, bind, and audit one released local target."""

        observed = json.loads(_json(observed_identity))
        with _transaction_scope(
            self.conn, "research_local_spawn_target_recovery", immediate=True,
        ):
            before = self.get_local_execution(
                refs=refs, execution_id=execution_id,
            )
            launcher = None if before is None else before.get("launcher_identity")
            reclaimed = self.reclaim_expired_local_spawn_owner(
                refs=refs, execution_id=execution_id,
                expected_version=expected_version, owner_token=owner_token,
                owner_lease_expires_at=owner_lease_expires_at,
                observed_identity=observed,
            )
            bound = self.bind_local_process_identity(
                refs=refs, execution_id=execution_id,
                expected_version=int(reclaimed["version"]),
                owner_token=owner_token, identity=observed,
            )
            observation = self.record_local_recovery_observation(
                refs=refs, execution_id=execution_id,
                observed_version=expected_version, probe_outcome="present",
                decision="identity_reclaimed",
                detail_code="released_target_bound_supervision_deferred",
                expected_identity_hash=(
                    canonical_hash(launcher)
                    if isinstance(launcher, Mapping) else None
                ),
                observed_identity_hash=canonical_hash(observed),
            )
            return {**bound, "recovery_observation": observation}

    def finalize_local_execution(
        self,
        *,
        refs: CoreRefs,
        execution_id: str,
        expected_version: int,
        owner_token: str,
        request_hash: str,
        terminal_state: str,
        provider_side_effect_id: str,
        result_summary: str,
        terminal_receipt: Mapping[str, Any],
    ) -> Mapping[str, Any]:
        """Finalize an execution which has no dedicated supervisor binding."""

        return self._finalize_local_execution(
            refs=refs, execution_id=execution_id,
            expected_version=expected_version, owner_token=owner_token,
            request_hash=request_hash, terminal_state=terminal_state,
            provider_side_effect_id=provider_side_effect_id,
            result_summary=result_summary,
            terminal_receipt=terminal_receipt,
            supervisor_envelope_hash=None,
        )

    def _finalize_local_execution(
        self,
        *,
        refs: CoreRefs,
        execution_id: str,
        expected_version: int,
        owner_token: str,
        request_hash: str,
        terminal_state: str,
        provider_side_effect_id: str,
        result_summary: str,
        terminal_receipt: Mapping[str, Any],
        supervisor_envelope_hash: Optional[str],
    ) -> Mapping[str, Any]:
        if terminal_state not in {
            "completed", "failed", "cancelled", "timed_out",
        }:
            raise ResearchError(
                "research.local_execution_terminal_invalid",
                "local execution terminal state is invalid",
            )
        outcome = "completed" if terminal_state == "completed" else "failed"
        terminal_receipt_value = json.loads(_json(terminal_receipt))
        if (
            any(
                str(field).startswith("supervisor_")
                for field in terminal_receipt_value
            )
            or
            terminal_receipt_value.get("execution_id") != execution_id
            or terminal_receipt_value.get("request_hash") != request_hash
            or terminal_receipt_value.get("state") != terminal_state
            or terminal_receipt_value.get("execution_version")
            != expected_version + 1
            or terminal_receipt_value.get("provider_side_effect_id")
            != provider_side_effect_id
            or terminal_receipt_value.get("result_summary") != result_summary
        ):
            raise ResearchError(
                "research.local_execution_terminal_invalid",
                "local terminal receipt does not bind the ledger transition",
            )
        terminal_receipt_hash = canonical_hash(terminal_receipt_value)
        with _transaction_scope(
            self.conn, "research_local_execution_finalize", immediate=True,
        ):
            current = self.conn.execute(
                """SELECT identity_hash FROM template_core_research_local_executions_v1
                   WHERE execution_id=? AND workspace_id=?""",
                (execution_id, refs.workspace_id),
            ).fetchone()
            supervisor_binding = self.conn.execute(
                """SELECT execution_id
                   FROM template_core_research_local_supervisor_bindings_v1
                   WHERE execution_id=? AND workspace_id=?""",
                (execution_id, refs.workspace_id),
            ).fetchone()
            supervisor_provenance = self.conn.execute(
                """SELECT envelope_hash
                   FROM template_core_research_local_supervisor_terminals_v1
                   WHERE execution_id=? AND workspace_id=?""",
                (execution_id, refs.workspace_id),
            ).fetchone()
            if supervisor_binding is not None and (
                supervisor_envelope_hash is None
                or supervisor_provenance is None
                or supervisor_provenance["envelope_hash"]
                != supervisor_envelope_hash
            ):
                raise ResearchError(
                    "research.local_supervisor_terminal_required",
                    "bound local execution requires a signed supervisor terminal envelope",
                )
            if supervisor_binding is None and supervisor_envelope_hash is not None:
                raise ResearchError(
                    "research.local_supervisor_terminal_mismatch",
                    "supervisor terminal provenance lacks a pre-release binding",
                )
            if (
                current is None
                or current["identity_hash"] is None
                or terminal_receipt_value.get("observed_identity_hash")
                != current["identity_hash"]
                or not isinstance(terminal_receipt_value.get("return_code"), int)
                or isinstance(terminal_receipt_value.get("return_code"), bool)
                or terminal_receipt_value.get("process_group_gone") is not True
                or (
                    terminal_state == "completed"
                    and (
                        terminal_receipt_value.get("return_code") != 0
                        or terminal_receipt_value.get("termination_reason")
                        != "clean_exit"
                    )
                )
                or (
                    terminal_state == "cancelled"
                    and terminal_receipt_value.get("termination_reason")
                    != "cancel_request"
                )
                or (
                    terminal_state == "timed_out"
                    and terminal_receipt_value.get("termination_reason") != "timeout"
                )
                or any(
                    not isinstance(terminal_receipt_value.get(stream), Mapping)
                    or terminal_receipt_value.get(stream, {}).get("path")
                    != f"{stream}.log"
                    or re.fullmatch(
                        r"[0-9a-f]{64}",
                        str(terminal_receipt_value.get(stream, {}).get("sha256") or ""),
                    ) is None
                    or not isinstance(
                        terminal_receipt_value.get(stream, {}).get("size_bytes"), int,
                    )
                    or isinstance(
                        terminal_receipt_value.get(stream, {}).get("size_bytes"), bool,
                    )
                    or terminal_receipt_value.get(stream, {}).get("size_bytes") < 0
                    for stream in ("stdout", "stderr")
                )
            ):
                raise ResearchError(
                    "research.local_execution_terminal_invalid",
                    "local terminal receipt lacks bound process and log evidence",
                )
            self._verify_local_terminal_evidence(
                execution=self._read_local_execution(
                    self.conn.execute(
                        """SELECT * FROM template_core_research_local_executions_v1
                           WHERE execution_id=?""",
                        (execution_id,),
                    ).fetchone()
                ),
                identity_hash=str(current["identity_hash"]),
                terminal_receipt=terminal_receipt_value,
            )
            updated = self.conn.execute(
                """UPDATE template_core_research_local_executions_v1
                   SET state=?,version=version+1,terminal_at=?,updated_at=?,
                       owner_token=NULL,owner_lease_expires_at=NULL,
                       terminal_receipt_json=?,terminal_receipt_hash=?
                   WHERE execution_id=? AND workspace_id=? AND project_id=?
                     AND task_id=? AND plan_id=? AND run_id=? AND actor_id=?
                     AND state IN ('running','cancel_requested','terminating')
                     AND version=? AND owner_token=?
                     AND julianday(owner_lease_expires_at)>julianday(?)""",
                (
                    terminal_state, _utc_now(), _utc_now(),
                    _json(terminal_receipt_value), terminal_receipt_hash,
                    execution_id,
                    refs.workspace_id, refs.project_id, refs.task_id, refs.plan_id,
                    refs.run_id, refs.actor_id, expected_version, owner_token,
                    _utc_now(),
                ),
            )
            if updated.rowcount != 1:
                raise ResearchError(
                    "research.local_execution_terminal_conflict",
                    "local execution terminal write lost its compare-and-swap",
                )
            authorization = self.conn.execute(
                """SELECT execution_lease_id
                   FROM template_core_research_execution_authorizations_v1
                   WHERE workspace_id=? AND request_hash=?""",
                (refs.workspace_id, request_hash),
            ).fetchone()
            if authorization is None:
                raise ResearchError(
                    "research.local_execution_authorization_invalid",
                    "local terminal write lost its authorization",
                )
            self.finalize_execution_authorization(
                refs=refs,
                execution_lease_id=authorization["execution_lease_id"],
                request_hash=request_hash, outcome=outcome,
                provider_side_effect_id=provider_side_effect_id,
                result_summary=result_summary,
            )
            return self._read_local_execution(self.conn.execute(
                """SELECT * FROM template_core_research_local_executions_v1
                   WHERE execution_id=?""", (execution_id,),
            ).fetchone())

    def consume_local_supervisor_terminal_envelope(
        self,
        *,
        refs: CoreRefs,
        envelope: Mapping[str, Any],
    ) -> Mapping[str, Any]:
        """Consume one independently signed supervisor terminal envelope.

        This is a verifier/commit boundary only.  Core never creates this
        envelope and an unsigned sidecar, PID disappearance, or identity probe
        cannot enter this path.
        """

        if self.receipt_verifier is None:
            raise ResearchError(
                "research.local_supervisor_verifier_missing",
                "local supervisor terminal consumption requires a public verifier",
            )
        value = json.loads(_json(envelope))
        if not isinstance(value, Mapping):
            raise ResearchError(
                "research.local_supervisor_terminal_invalid",
                "local supervisor terminal envelope must be an object",
            )
        payload = value.get("payload")
        proof = value.get("proof")
        expected_payload_fields = {
            "authority", "supervisor_id", "supervisor_epoch",
            "supervisor_key_id", "supervisor_key_fingerprint",
            "schema_version", "supervisor_capability_hash",
            "workspace_id", "project_id", "task_id", "plan_id", "run_id",
            "actor_id", "execution_id", "attempt_id", "execution_version",
            "owner_token", "request_hash", "authorization_receipt_hash",
            "admission_receipt_hash", "execution_spec_hash",
            "policy_snapshot_hash", "output_identity_hash",
            "observed_identity_hash", "pgid", "state", "return_code",
            "termination_reason", "process_group_gone", "stdout", "stderr",
            "observed_at",
        }
        if (
            set(value) != {"payload", "proof", "receipt_hash"}
            or not isinstance(payload, Mapping)
            or not isinstance(proof, Mapping)
            or set(payload) != expected_payload_fields
            or set(proof) != {
                "algorithm", "key_id", "key_fingerprint_sha256", "purpose",
                "payload_sha256", "value",
            }
            or value.get("receipt_hash")
            != canonical_hash({"payload": dict(payload), "proof": dict(proof)})
            or payload.get("authority") != "local_supervisor"
            or payload.get("schema_version")
            != "research.local-supervisor-terminal-envelope/v1"
            or proof.get("algorithm") != "ed25519"
            or proof.get("purpose") != "research.local-supervisor-terminal.v1"
            or proof.get("payload_sha256") != canonical_hash(payload)
            or payload.get("supervisor_key_id") != proof.get("key_id")
            or payload.get("supervisor_key_fingerprint")
            != proof.get("key_fingerprint_sha256")
            or proof.get("key_id") == getattr(self.issuer, "key_id", None)
            or proof.get("key_fingerprint_sha256")
            == getattr(self.issuer, "public_key_fingerprint", None)
            or _RESEARCH_SAFE_ID.fullmatch(
                str(payload.get("supervisor_id") or "")
            ) is None
            or _RESEARCH_SAFE_ID.fullmatch(
                str(payload.get("supervisor_epoch") or "")
            ) is None
            or _RESEARCH_SAFE_ID.fullmatch(
                str(payload.get("owner_token") or "")
            ) is None
            or not isinstance(payload.get("execution_version"), int)
            or isinstance(payload.get("execution_version"), bool)
            or int(payload.get("execution_version")) < 1
            or any(
                not isinstance(payload.get(stream), Mapping)
                or set(payload.get(stream, {}))
                != {"path", "sha256", "size_bytes"}
                for stream in ("stdout", "stderr")
            )
        ):
            raise ResearchError(
                "research.local_supervisor_terminal_invalid",
                "local supervisor terminal envelope is not canonical",
            )
        expected_scope = {
            field: getattr(refs, field) for field in refs.__dataclass_fields__
        }
        if any(payload.get(field) != expected for field, expected in expected_scope.items()):
            raise ResearchError(
                "research.local_supervisor_terminal_mismatch",
                "local supervisor terminal envelope changed Core scope",
            )
        observed_at = _parse_aware_time(
            str(payload.get("observed_at") or ""), field="observed_at",
        )
        if observed_at > datetime.now(timezone.utc) + timedelta(minutes=5):
            raise ResearchError(
                "research.local_supervisor_terminal_invalid",
                "local supervisor terminal observation is in the future",
            )
        bindings = {
            **expected_scope,
            "authority": "local_supervisor",
            "supervisor_id": payload["supervisor_id"],
            "supervisor_epoch": payload["supervisor_epoch"],
            "execution_id": payload["execution_id"],
            "execution_version": payload["execution_version"],
            "request_hash": payload["request_hash"],
            "observed_identity_hash": payload["observed_identity_hash"],
            "state": payload["state"],
            "observed_at": payload["observed_at"],
        }
        try:
            verification = self.receipt_verifier.verify(
                payload,
                proof,
                purpose="research.local-supervisor-terminal.v1",
                expected_bindings=bindings,
            )
        except Exception as exc:
            raise ResearchError(
                "research.local_supervisor_terminal_untrusted",
                "local supervisor terminal signature or trust epoch is invalid",
            ) from exc
        if (
            verification.get("verified") is not True
            or verification.get("key_id") != proof.get("key_id")
            or verification.get("key_fingerprint_sha256")
            != proof.get("key_fingerprint_sha256")
            or verification.get("purpose")
            != "research.local-supervisor-terminal.v1"
            or verification.get("revocation_checked") is not True
            or re.fullmatch(
                r"[0-9a-f]{64}",
                str(verification.get("trust_store_hash") or ""),
            ) is None
            or re.fullmatch(
                r"[0-9a-f]{64}",
                str(verification.get("verification_receipt_hash") or ""),
            ) is None
        ):
            raise ResearchError(
                "research.local_supervisor_terminal_untrusted",
                "local supervisor terminal verifier omitted its key epoch",
            )
        verification_value = json.loads(_json(verification))
        verification_json = _json(verification_value)
        verification_hash = canonical_hash(verification_value)
        execution_id = str(payload["execution_id"])
        expected_version = int(payload["execution_version"])
        with _transaction_scope(
            self.conn, "research_local_supervisor_terminal", immediate=True,
        ):
            execution_row = self.conn.execute(
                """SELECT * FROM template_core_research_local_executions_v1
                   WHERE execution_id=? AND workspace_id=? AND project_id=?
                     AND task_id=? AND plan_id=? AND run_id=? AND actor_id=?""",
                (
                    execution_id, refs.workspace_id, refs.project_id,
                    refs.task_id, refs.plan_id, refs.run_id, refs.actor_id,
                ),
            ).fetchone()
            if execution_row is None:
                raise ResearchError(
                    "research.local_execution_not_found",
                    "supervisor terminal execution is outside the authenticated scope",
                )
            execution = self._read_local_execution(execution_row)
            if execution.get("state") in {
                "completed", "failed", "cancelled", "timed_out",
            }:
                provenance = self.conn.execute(
                    """SELECT *
                       FROM template_core_research_local_supervisor_terminals_v1
                       WHERE execution_id=? AND workspace_id=?""",
                    (execution_id, refs.workspace_id),
                ).fetchone()
                if (
                    provenance is not None
                    and provenance["envelope_hash"] == value["receipt_hash"]
                    and provenance["envelope_json"] == _json(value)
                    and provenance["verification_json"] == verification_json
                    and provenance["verification_hash"] == verification_hash
                ):
                    return {
                        **execution,
                        "supervisor_terminal_envelope_hash": value[
                            "receipt_hash"
                        ],
                        "supervisor_terminal_verified": True,
                    }
                raise ResearchError(
                    "research.local_supervisor_terminal_conflict",
                    "terminal execution is already bound to different evidence",
                )
            authorization = self.conn.execute(
                """SELECT * FROM template_core_research_execution_authorizations_v1
                   WHERE workspace_id=? AND request_hash=?""",
                (refs.workspace_id, payload["request_hash"]),
            ).fetchone()
            authorization_receipt = (
                None if authorization is None
                else json.loads(authorization["receipt_json"])
            )
            supervisor_binding = self.conn.execute(
                """SELECT *
                   FROM template_core_research_local_supervisor_bindings_v1
                   WHERE execution_id=? AND workspace_id=?""",
                (execution_id, refs.workspace_id),
            ).fetchone()
            if (
                execution.get("version") != expected_version
                or execution.get("attempt_id") != payload.get("attempt_id")
                or execution.get("owner_token") != payload.get("owner_token")
                or execution.get("request_hash") != payload.get("request_hash")
                or execution.get("spec_hash") != payload.get("execution_spec_hash")
                or canonical_hash({
                    "request_hash": execution.get("request_hash"),
                    "spec_hash": execution.get("spec_hash"),
                    "authorization_receipt_hash": payload.get(
                        "authorization_receipt_hash"
                    ),
                    "admission_receipt_hash": payload.get(
                        "admission_receipt_hash"
                    ),
                }) != payload.get("policy_snapshot_hash")
                or (execution.get("spec") or {}).get("admission_receipt_hash")
                != payload.get("admission_receipt_hash")
                or execution.get("output_identity_hash")
                != payload.get("output_identity_hash")
                or execution.get("identity_hash")
                != payload.get("observed_identity_hash")
                or authorization is None
                or authorization_receipt is None
                or authorization_receipt.get("receipt_hash")
                != payload.get("authorization_receipt_hash")
                or supervisor_binding is None
                or supervisor_binding["supervisor_id"]
                != payload.get("supervisor_id")
                or supervisor_binding["supervisor_epoch"]
                != payload.get("supervisor_epoch")
                or supervisor_binding["key_id"]
                != payload.get("supervisor_key_id")
                or supervisor_binding["key_fingerprint_sha256"]
                != payload.get("supervisor_key_fingerprint")
                or supervisor_binding["capability_hash"]
                != payload.get("supervisor_capability_hash")
            ):
                raise ResearchError(
                    "research.local_supervisor_terminal_mismatch",
                    "local supervisor terminal envelope changed durable execution bindings",
                )
            self._verify_execution_authorization_receipt(authorization)
            release_at = _parse_aware_time(
                str(execution.get("launcher_release_requested_at") or ""),
                field="launcher_release_requested_at",
            )
            if observed_at < release_at:
                raise ResearchError(
                    "research.local_supervisor_terminal_invalid",
                    "local supervisor terminal observation predates launch release",
                )
            terminal_state = str(payload["state"])
            return_code = payload["return_code"]
            termination_reason = str(payload["termination_reason"])
            timeout_seconds = (execution.get("spec") or {}).get(
                "timeout_seconds"
            )
            if (
                terminal_state == "failed"
                and (
                    not isinstance(return_code, int)
                    or isinstance(return_code, bool)
                    or return_code == 0
                    or termination_reason not in {
                        "nonzero_exit", "supervision_failure",
                    }
                )
                or terminal_state == "cancelled"
                and not execution.get("cancel_request_hash")
                or terminal_state == "timed_out"
                and (
                    not isinstance(timeout_seconds, (int, float))
                    or isinstance(timeout_seconds, bool)
                    or not math.isfinite(float(timeout_seconds))
                    or timeout_seconds <= 0
                    or observed_at
                    < release_at + timedelta(seconds=timeout_seconds)
                )
            ):
                raise ResearchError(
                    "research.local_supervisor_terminal_invalid",
                    "local supervisor terminal state lacks durable intent evidence",
                )
            provider_side_effect_id = "local_process_" + str(
                payload["attempt_id"]
            )
            result_summary = (
                f"local supervisor terminal state {terminal_state} "
                f"return_code={return_code}"
            )
            terminal_receipt = {
                "execution_id": execution_id,
                "execution_version": expected_version + 1,
                "request_hash": payload["request_hash"],
                "authorization_receipt_hash": payload[
                    "authorization_receipt_hash"
                ],
                "admission_receipt_hash": payload["admission_receipt_hash"],
                "execution_spec_hash": payload["execution_spec_hash"],
                "state": payload["state"],
                "provider_side_effect_id": provider_side_effect_id,
                "result_summary": result_summary,
                "observed_identity_hash": payload["observed_identity_hash"],
                "pgid": payload["pgid"],
                "return_code": payload["return_code"],
                "process_group_gone": payload["process_group_gone"],
                "termination_reason": payload["termination_reason"],
                "stdout": dict(payload["stdout"]),
                "stderr": dict(payload["stderr"]),
            }
            self.conn.execute(
                """INSERT INTO template_core_research_local_supervisor_terminals_v1(
                       execution_id,workspace_id,envelope_json,envelope_hash,
                       verification_json,verification_hash,consumed_at
                   ) VALUES(?,?,?,?,?,?,?)""",
                (
                    execution_id, refs.workspace_id, _json(value),
                    value["receipt_hash"], verification_json,
                    verification_hash, _utc_now(),
                ),
            )
            finalized = self._finalize_local_execution(
                refs=refs, execution_id=execution_id,
                expected_version=expected_version,
                owner_token=str(payload["owner_token"]),
                request_hash=str(payload["request_hash"]),
                terminal_state=terminal_state,
                provider_side_effect_id=provider_side_effect_id,
                result_summary=result_summary,
                terminal_receipt=terminal_receipt,
                supervisor_envelope_hash=str(value["receipt_hash"]),
            )
            return {
                **finalized,
                "supervisor_terminal_envelope_hash": value["receipt_hash"],
                "supervisor_terminal_verified": True,
            }

    @staticmethod
    def _verify_local_terminal_evidence(
        *,
        execution: Mapping[str, Any],
        identity_hash: str,
        terminal_receipt: Mapping[str, Any],
    ) -> None:
        """Verify process absence and exact logs from the Core-bound filesystem."""

        spec = execution.get("spec") or {}
        output_identity = execution.get("output_identity") or {}
        process_identity = execution.get("identity") or {}
        workdir = spec.get("workdir")
        output_name = spec.get("output_dir_name")
        if (
            not isinstance(workdir, Mapping)
            or not isinstance(workdir.get("path"), str)
            or not os.path.isabs(workdir["path"])
            or not isinstance(workdir.get("device"), int)
            or not isinstance(workdir.get("inode"), int)
            or not isinstance(output_name, str)
            or re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._-]{0,127}", output_name)
            is None
            or not isinstance(output_identity.get("device"), int)
            or not isinstance(output_identity.get("inode"), int)
            or isinstance(output_identity.get("device"), bool)
            or isinstance(output_identity.get("inode"), bool)
            or terminal_receipt.get("observed_identity_hash") != identity_hash
            or terminal_receipt.get("pgid") != process_identity.get("pgid")
        ):
            raise ResearchError(
                "research.local_execution_terminal_invalid",
                "local terminal evidence is not bound to a Core filesystem scope",
            )
        pgid = terminal_receipt.get("pgid")
        if not isinstance(pgid, int) or isinstance(pgid, bool) or pgid <= 1:
            raise ResearchError(
                "research.local_execution_terminal_invalid",
                "local terminal evidence lacks a process-group identity",
            )
        try:
            os.killpg(pgid, 0)
        except ProcessLookupError:
            pass
        except (PermissionError, OSError) as exc:
            raise ResearchError(
                "research.local_execution_terminal_invalid",
                "local process-group absence could not be verified",
            ) from exc
        else:
            raise ResearchError(
                "research.local_execution_terminal_invalid",
                "local process group is still present",
            )
        descriptors: list[int] = []
        try:
            workdir_fd = os.open(
                workdir["path"],
                os.O_RDONLY | getattr(os, "O_DIRECTORY", 0)
                | getattr(os, "O_NOFOLLOW", 0),
            )
            descriptors.append(workdir_fd)
            workdir_stat = os.fstat(workdir_fd)
            if (
                int(workdir_stat.st_dev) != workdir["device"]
                or int(workdir_stat.st_ino) != workdir["inode"]
            ):
                raise ResearchError(
                    "research.local_execution_terminal_invalid",
                    "local workdir identity changed before terminal verification",
                )
            output_fd = os.open(
                output_name,
                os.O_RDONLY | getattr(os, "O_DIRECTORY", 0)
                | getattr(os, "O_NOFOLLOW", 0),
                dir_fd=workdir_fd,
            )
            descriptors.append(output_fd)
            output_stat = os.fstat(output_fd)
            if (
                int(output_stat.st_dev) != output_identity["device"]
                or int(output_stat.st_ino) != output_identity["inode"]
            ):
                raise ResearchError(
                    "research.local_execution_terminal_invalid",
                    "local output directory identity changed before terminal verification",
                )
            for stream in ("stdout", "stderr"):
                bound_log = output_identity.get(stream)
                if not isinstance(bound_log, Mapping):
                    raise ResearchError(
                        "research.local_execution_terminal_invalid",
                        "local terminal log identity is not bound",
                    )
                log_fd = os.open(
                    f"{stream}.log",
                    os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0),
                    dir_fd=output_fd,
                )
                descriptors.append(log_fd)
                log_stat = os.fstat(log_fd)
                if (
                    not stat.S_ISREG(log_stat.st_mode)
                    or int(log_stat.st_dev) != bound_log.get("device")
                    or int(log_stat.st_ino) != bound_log.get("inode")
                    or int(log_stat.st_mode) != bound_log.get("mode")
                    or int(log_stat.st_nlink) != bound_log.get("nlink")
                ):
                    raise ResearchError(
                        "research.local_execution_terminal_invalid",
                        "local terminal log identity changed",
                    )
                digest = hashlib.sha256()
                while True:
                    chunk = os.read(log_fd, 1024 * 1024)
                    if not chunk:
                        break
                    digest.update(chunk)
                claimed = terminal_receipt[stream]
                if (
                    digest.hexdigest() != claimed["sha256"]
                    or int(log_stat.st_size) != claimed["size_bytes"]
                ):
                    raise ResearchError(
                        "research.local_execution_terminal_invalid",
                        "local terminal log evidence changed",
                    )
        except ResearchError:
            raise
        except OSError as exc:
            raise ResearchError(
                "research.local_execution_terminal_invalid",
                "local terminal filesystem evidence is unavailable",
            ) from exc
        finally:
            for descriptor in reversed(descriptors):
                try:
                    os.close(descriptor)
                except OSError:
                    pass

    def fail_local_execution_before_bind(
        self,
        *,
        refs: CoreRefs,
        execution_id: str,
        expected_version: int,
        owner_token: str,
        request_hash: str,
        provider_side_effect_id: str,
        result_summary: str,
    ) -> Mapping[str, Any]:
        """Atomically close a claimed launch that never reached identity bind."""

        terminal_receipt = {
            "execution_id": execution_id,
            "execution_version": expected_version + 1,
            "request_hash": request_hash,
            "state": "failed",
            "provider_side_effect_id": provider_side_effect_id,
            "result_summary": result_summary,
        }
        with _transaction_scope(
            self.conn, "research_local_execution_prebind_failure", immediate=True,
        ):
            updated = self.conn.execute(
                """UPDATE template_core_research_local_executions_v1
                   SET state='failed',version=version+1,terminal_at=?,updated_at=?,
                       owner_token=NULL,owner_lease_expires_at=NULL,
                       terminal_receipt_json=?,terminal_receipt_hash=?
                   WHERE execution_id=? AND workspace_id=? AND project_id=?
                     AND task_id=? AND plan_id=? AND run_id=? AND actor_id=?
                     AND state='spawn_pending' AND version=? AND owner_token=?
                     AND identity_json IS NULL
                     AND launcher_release_requested_at IS NULL
                     AND julianday(owner_lease_expires_at)>julianday(?)""",
                (
                    _utc_now(), _utc_now(), _json(terminal_receipt),
                    canonical_hash(terminal_receipt), execution_id, refs.workspace_id,
                    refs.project_id, refs.task_id, refs.plan_id, refs.run_id,
                    refs.actor_id, expected_version, owner_token, _utc_now(),
                ),
            )
            if updated.rowcount != 1:
                raise ResearchError(
                    "research.local_execution_terminal_conflict",
                    "local pre-bind failure lost its compare-and-swap",
                )
            authorization = self.conn.execute(
                """SELECT execution_lease_id
                   FROM template_core_research_execution_authorizations_v1
                   WHERE workspace_id=? AND request_hash=?""",
                (refs.workspace_id, request_hash),
            ).fetchone()
            if authorization is None:
                raise ResearchError(
                    "research.local_execution_authorization_invalid",
                    "local pre-bind failure lost its authorization",
                )
            self.finalize_execution_authorization(
                refs=refs, execution_lease_id=authorization["execution_lease_id"],
                request_hash=request_hash, outcome="failed",
                provider_side_effect_id=provider_side_effect_id,
                result_summary=result_summary,
            )
            return self._read_local_execution(self.conn.execute(
                """SELECT * FROM template_core_research_local_executions_v1
                   WHERE execution_id=?""", (execution_id,),
            ).fetchone())

    def _read_local_execution(self, row: sqlite3.Row) -> Mapping[str, Any]:
        try:
            spec = json.loads(row["spec_json"])
            output_identity = (
                json.loads(row["output_identity_json"])
                if row["output_identity_json"] is not None else None
            )
            identity = (
                json.loads(row["identity_json"])
                if row["identity_json"] is not None else None
            )
            launcher_identity = (
                json.loads(row["launcher_identity_json"])
                if row["launcher_identity_json"] is not None else None
            )
            terminal_receipt = (
                json.loads(row["terminal_receipt_json"])
                if row["terminal_receipt_json"] is not None else None
            )
        except (TypeError, ValueError, json.JSONDecodeError) as exc:
            raise ResearchError(
                "research.local_execution_integrity_invalid",
                "local execution storage is malformed",
            ) from exc
        release_requested_at = row["launcher_release_requested_at"]
        if release_requested_at is not None:
            try:
                release_time = datetime.fromisoformat(
                    str(release_requested_at).replace("Z", "+00:00")
                )
            except (TypeError, ValueError) as exc:
                raise ResearchError(
                    "research.local_execution_integrity_invalid",
                    "local launcher release timestamp is malformed",
                ) from exc
            if release_time.tzinfo is None:
                raise ResearchError(
                    "research.local_execution_integrity_invalid",
                    "local launcher release timestamp is not timezone-aware",
                )
        if (
            canonical_hash(spec) != row["spec_hash"]
            or (output_identity is None) != (row["output_identity_hash"] is None)
            or output_identity is not None
            and canonical_hash(output_identity) != row["output_identity_hash"]
            or launcher_identity is not None and output_identity is None
            or (identity is None) != (row["identity_hash"] is None)
            or (launcher_identity is None)
            != (row["launcher_identity_hash"] is None)
            or launcher_identity is not None
            and canonical_hash(launcher_identity)
            != row["launcher_identity_hash"]
            or identity is not None
            and canonical_hash(identity) != row["identity_hash"]
            or release_requested_at is not None
            and launcher_identity is None
            or identity is not None
            and release_requested_at is None
            or row["state"] in {
                "running", "cancel_requested", "terminating", "unknown",
            }
            and identity is None
            or (terminal_receipt is None)
            != (row["terminal_receipt_hash"] is None)
            or terminal_receipt is not None
            and canonical_hash(terminal_receipt) != row["terminal_receipt_hash"]
            or row["state"] in {
                "completed", "failed", "cancelled", "timed_out",
            }
            and (
                terminal_receipt is None
                or row["terminal_at"] is None
                or row["owner_token"] is not None
                or row["owner_lease_expires_at"] is not None
            )
            or row["state"] not in {
                "completed", "failed", "cancelled", "timed_out",
            }
            and terminal_receipt is not None
        ):
            raise ResearchError(
                "research.local_execution_integrity_invalid",
                "local execution storage failed integrity readback",
            )
        return {
            **dict(row), "spec": spec, "output_identity": output_identity,
            "identity": identity,
            "launcher_identity": launcher_identity,
            "terminal_receipt": terminal_receipt,
        }

    def prepare_attempt_dispatch_once(
        self,
        *,
        refs: CoreRefs,
        operation_request_hash: str,
        attempt_id: str,
        gateway_audience: str,
        gateway_origin_hash: str,
        gateway_signer_key_id: str,
        gateway_signer_fingerprint: str,
    ) -> Mapping[str, Any]:
        """Atomically freeze launch authority before any gateway side effect."""

        _require_lower_sha256(operation_request_hash, "Attempt execution request hash")
        if _RESEARCH_SAFE_ID.fullmatch(attempt_id) is None:
            raise ResearchError(
                "research.attempt_execute_authority_invalid",
                "Attempt execution id is invalid",
            )
        for label, value in (
            ("gateway_audience", gateway_audience),
            ("gateway_signer_key_id", gateway_signer_key_id),
        ):
            if not isinstance(value, str) or _RESEARCH_SAFE_ID.fullmatch(value) is None:
                raise ResearchError(
                    "research.attempt_execute_authority_invalid",
                    f"{label} is invalid",
                )
        _require_lower_sha256(gateway_origin_hash, "Gateway origin hash")
        _require_lower_sha256(
            gateway_signer_fingerprint, "Gateway signer fingerprint",
        )
        with _transaction_scope(
            self.conn, "research_attempt_dispatch_authorization", immediate=True,
        ):
            replay = self.conn.execute(
                """SELECT *
                   FROM template_core_research_attempt_dispatch_authorizations_v1
                   WHERE operation_request_hash=?""",
                (operation_request_hash,),
            ).fetchone()
            if replay is not None:
                return self._read_attempt_dispatch_authorization(
                    replay, refs=refs, attempt_id=attempt_id,
                    gateway_audience=gateway_audience,
                    gateway_origin_hash=gateway_origin_hash,
                    gateway_signer_key_id=gateway_signer_key_id,
                    gateway_signer_fingerprint=gateway_signer_fingerprint,
                )

            operation = self.conn.execute(
                """SELECT request_json FROM template_research_operations_v1
                   WHERE request_hash=? AND workspace_id=? AND project_id=?
                     AND run_id=? AND operation='attempts/execute'
                     AND status IN ('executing','reconciling')""",
                (
                    operation_request_hash, refs.workspace_id, refs.project_id,
                    refs.run_id,
                ),
            ).fetchone()
            attempt_row = self.conn.execute(
                """SELECT * FROM template_domain_records_v1
                   WHERE workspace_id=? AND project_id=? AND namespace='research_lab'
                     AND kind='job_attempt' AND record_id=?""",
                (refs.workspace_id, refs.project_id, attempt_id),
            ).fetchone()
            if operation is None or attempt_row is None:
                raise ResearchError(
                    "research.attempt_execute_authority_invalid",
                    "Attempt execution intent or prepared Attempt is missing",
                )
            try:
                operation_request = json.loads(operation["request_json"])
            except (TypeError, ValueError, json.JSONDecodeError) as exc:
                raise ResearchError(
                    "research.attempt_execute_authority_invalid",
                    "Attempt execution operation intent is not canonical",
                ) from exc
            body = dict(operation_request.get("body") or {})
            attempt = _verified_stored_record(attempt_row)
            expected_tool = {
                "local": "research_lab.tool.local_execute",
                "ssh": "research_lab.tool.ssh_execute",
                "slurm": "research_lab.tool.slurm_execute",
            }.get(str(attempt.get("executor") or ""))
            if (
                _json(operation_request) != operation["request_json"]
                or canonical_hash(operation_request) != operation_request_hash
                or body.get("attempt_id") != attempt_id
                or expected_tool is None
            ):
                raise ResearchError(
                    "research.attempt_execute_authority_invalid",
                    "Attempt execution intent changed before launch authorization",
                )
            authorization_receipt = self.authorize_execute_once(
                refs=refs,
                tool_id=expected_tool,
                prepared_action_id=str(body.get("prepared_action_id") or ""),
                approval_id=str(body.get("approval_id") or ""),
                request_hash=operation_request_hash,
            )
            authority = self.get_attempt_execution_authority(
                refs=refs,
                operation_request_hash=operation_request_hash,
                attempt_id=attempt_id,
            )
            attempt = authority["attempt"]
            trial = authority["trial"]
            target = authority["compute_target"]
            attempt_version = int(attempt["version"])
            trial_version = int(trial["version"])
            attempt_history = self.conn.execute(
                """SELECT value_hash,history_hash
                   FROM template_domain_record_history_v1
                   WHERE workspace_id=? AND project_id=? AND namespace='research_lab'
                     AND kind='job_attempt' AND record_id=? AND version=?""",
                (
                    refs.workspace_id, refs.project_id, attempt_id,
                    attempt_version,
                ),
            ).fetchone()
            trial_history = self.conn.execute(
                """SELECT value_hash,history_hash
                   FROM template_domain_record_history_v1
                   WHERE workspace_id=? AND project_id=? AND namespace='research_lab'
                     AND kind='trial' AND record_id=? AND version=?""",
                (
                    refs.workspace_id, refs.project_id, attempt["trial_id"],
                    trial_version,
                ),
            ).fetchone()
            if attempt_history is None or trial_history is None:
                raise ResearchError(
                    "research.attempt_execute_authority_invalid",
                    "Attempt launch history is incomplete",
                )
            target_snapshot = {
                key: target[key]
                for key in (
                    "workspace_id", "project_id", "compute_target_id", "executor",
                    "status", "budget_allowed", "concurrency_allowed",
                    "retry_allowed", "approval_satisfied", "max_attempt_number",
                    "configured_at",
                )
            }
            launch_spec = {
                "schema_version": "research-attempt-launch-spec/v1",
                "operation_request_hash": operation_request_hash,
                **{field: getattr(refs, field) for field in refs.__dataclass_fields__},
                **body,
                "trial_id": attempt["trial_id"],
                "attempt_version": attempt_version,
                "attempt_value_hash": attempt_history["value_hash"],
                "attempt_history_hash": attempt_history["history_hash"],
                "trial_version": trial_version,
                "trial_value_hash": trial_history["value_hash"],
                "trial_history_hash": trial_history["history_hash"],
                "attempt_snapshot": {
                    key: value for key, value in attempt.items() if key != "version"
                },
                "trial_snapshot": {
                    key: value for key, value in trial.items() if key != "version"
                },
                "executor": attempt["executor"],
                "compute_target_id": attempt["compute_target_id"],
                "compute_target_snapshot": target_snapshot,
                "admission_receipt_hash": attempt["admission_receipt_hash"],
                "authorization_receipt_hash": authorization_receipt["receipt_hash"],
                "execution_lease_id": authority["authorization"]["execution_lease_id"],
                "tool_id": authority["authorization"]["tool_id"],
                "gateway_contract_version": "research-execution-gateway/v1",
                "workload_resolution": "gateway_protected_registry",
                "provider_idempotency_token": operation_request_hash,
                "gateway_audience": gateway_audience,
                "gateway_origin_hash": gateway_origin_hash,
                "gateway_signer_key_id": gateway_signer_key_id,
                "gateway_signer_fingerprint": gateway_signer_fingerprint,
            }
            launch_spec_hash = canonical_hash(launch_spec)
            authorized_at = str(authority["authorization"]["authorized_at"])
            payload = {
                "schema_version": "research-attempt-dispatch-authorization/v1",
                "operation_request_hash": operation_request_hash,
                **{field: getattr(refs, field) for field in refs.__dataclass_fields__},
                "attempt_id": attempt_id,
                "trial_id": attempt["trial_id"],
                "executor": attempt["executor"],
                "compute_target_id": attempt["compute_target_id"],
                "attempt_version": attempt_version,
                "attempt_value_hash": attempt_history["value_hash"],
                "attempt_history_hash": attempt_history["history_hash"],
                "trial_version": trial_version,
                "trial_value_hash": trial_history["value_hash"],
                "trial_history_hash": trial_history["history_hash"],
                "admission_receipt_hash": attempt["admission_receipt_hash"],
                "authorization_receipt_hash": authorization_receipt["receipt_hash"],
                "execution_lease_id": authority["authorization"]["execution_lease_id"],
                "launch_spec_hash": launch_spec_hash,
                "gateway_audience": gateway_audience,
                "gateway_origin_hash": gateway_origin_hash,
                "gateway_signer_key_id": gateway_signer_key_id,
                "gateway_signer_fingerprint": gateway_signer_fingerprint,
                "decision": "allow",
                "authorized_at": authorized_at,
            }
            receipt = self.issuer.issue_audited(
                self.conn,
                payload,
                purpose="research.attempt-dispatch-authorization.v1",
                created_at=authorized_at,
            )
            self.conn.execute(
                """INSERT INTO template_core_research_attempt_dispatch_authorizations_v1(
                       operation_request_hash,workspace_id,project_id,task_id,plan_id,
                       run_id,actor_id,attempt_id,trial_id,executor,compute_target_id,
                       attempt_version,attempt_value_hash,attempt_history_hash,
                       trial_version,trial_value_hash,trial_history_hash,
                       admission_receipt_hash,authorization_receipt_hash,
                       execution_lease_id,launch_spec_json,launch_spec_hash,
                       gateway_audience,gateway_origin_hash,gateway_signer_key_id,
                       gateway_signer_fingerprint,receipt_json,authorized_at
                   ) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
                (
                    operation_request_hash, refs.workspace_id, refs.project_id,
                    refs.task_id, refs.plan_id, refs.run_id, refs.actor_id,
                    attempt_id, attempt["trial_id"], attempt["executor"],
                    attempt["compute_target_id"], attempt_version,
                    attempt_history["value_hash"], attempt_history["history_hash"],
                    trial_version, trial_history["value_hash"],
                    trial_history["history_hash"], attempt["admission_receipt_hash"],
                    authorization_receipt["receipt_hash"],
                    authority["authorization"]["execution_lease_id"],
                    _json(launch_spec), launch_spec_hash,
                    gateway_audience, gateway_origin_hash, gateway_signer_key_id,
                    gateway_signer_fingerprint, _json(receipt), authorized_at,
                ),
            )
            stored = self.conn.execute(
                """SELECT *
                   FROM template_core_research_attempt_dispatch_authorizations_v1
                   WHERE operation_request_hash=?""",
                (operation_request_hash,),
            ).fetchone()
            assert stored is not None
            return self._read_attempt_dispatch_authorization(
                stored, refs=refs, attempt_id=attempt_id,
                gateway_audience=gateway_audience,
                gateway_origin_hash=gateway_origin_hash,
                gateway_signer_key_id=gateway_signer_key_id,
                gateway_signer_fingerprint=gateway_signer_fingerprint,
            )

    def _read_attempt_dispatch_authorization(
        self, row: sqlite3.Row, *, refs: CoreRefs, attempt_id: str,
        gateway_audience: str | None = None,
        gateway_origin_hash: str | None = None,
        gateway_signer_key_id: str | None = None,
        gateway_signer_fingerprint: str | None = None,
    ) -> Mapping[str, Any]:
        """Verify one immutable pre-effect launch snapshot and its Audit anchor."""

        if self.receipt_verifier is None:
            raise ResearchError(
                "research.attempt_execute_authority_invalid",
                "Attempt dispatch authorization requires a Core verifier",
            )
        try:
            launch_spec = json.loads(row["launch_spec_json"])
            receipt = json.loads(row["receipt_json"])
        except (TypeError, ValueError, json.JSONDecodeError) as exc:
            raise ResearchError(
                "research.attempt_execute_authority_invalid",
                "Attempt dispatch authorization is not canonical",
            ) from exc
        expected = {
            "schema_version": "research-attempt-dispatch-authorization/v1",
            "operation_request_hash": row["operation_request_hash"],
            **{field: row[field] for field in refs.__dataclass_fields__},
            "attempt_id": row["attempt_id"], "trial_id": row["trial_id"],
            "executor": row["executor"],
            "compute_target_id": row["compute_target_id"],
            "attempt_version": row["attempt_version"],
            "attempt_value_hash": row["attempt_value_hash"],
            "attempt_history_hash": row["attempt_history_hash"],
            "trial_version": row["trial_version"],
            "trial_value_hash": row["trial_value_hash"],
            "trial_history_hash": row["trial_history_hash"],
            "admission_receipt_hash": row["admission_receipt_hash"],
            "authorization_receipt_hash": row["authorization_receipt_hash"],
            "execution_lease_id": row["execution_lease_id"],
            "launch_spec_hash": row["launch_spec_hash"],
            "gateway_audience": row["gateway_audience"],
            "gateway_origin_hash": row["gateway_origin_hash"],
            "gateway_signer_key_id": row["gateway_signer_key_id"],
            "gateway_signer_fingerprint": row["gateway_signer_fingerprint"],
            "decision": "allow", "authorized_at": row["authorized_at"],
        }
        if (
            row["attempt_id"] != attempt_id
            or gateway_audience is not None and row["gateway_audience"] != gateway_audience
            or gateway_origin_hash is not None and row["gateway_origin_hash"] != gateway_origin_hash
            or gateway_signer_key_id is not None and row["gateway_signer_key_id"] != gateway_signer_key_id
            or gateway_signer_fingerprint is not None and row["gateway_signer_fingerprint"] != gateway_signer_fingerprint
            or any(row[field] != getattr(refs, field) for field in refs.__dataclass_fields__)
            or _json(launch_spec) != row["launch_spec_json"]
            or canonical_hash(launch_spec) != row["launch_spec_hash"]
            or _json(receipt) != row["receipt_json"]
            or any(receipt.get("payload", {}).get(key) != value for key, value in expected.items())
        ):
            raise ResearchError(
                "research.attempt_execute_authority_invalid",
                "Attempt dispatch authorization binding changed",
            )
        verified = require_core_receipt(
            receipt,
            trust=self.receipt_verifier,
            purpose="research.attempt-dispatch-authorization/v1",
            bindings=expected,
        )
        authorization = self.conn.execute(
            """SELECT * FROM template_core_research_execution_authorizations_v1
               WHERE workspace_id=? AND request_hash=?""",
            (row["workspace_id"], row["operation_request_hash"]),
        ).fetchone()
        if authorization is None:
            raise ResearchError(
                "research.attempt_execute_authority_invalid",
                "Attempt execution authorization history is missing",
            )
        authorization_receipt = self._verify_execution_authorization_receipt(
            authorization,
        )
        payload = dict(receipt.get("payload") or {})
        proof = dict(receipt.get("proof") or {})
        audit = self.conn.execute(
            """SELECT purpose,payload_hash,key_id,created_at
               FROM template_core_receipt_audit_v1 WHERE audit_id=?""",
            (str(payload.get("audit_id") or ""),),
        ).fetchone()
        if (
            verified.get("launch_spec_hash") != row["launch_spec_hash"]
            or authorization_receipt.get("receipt_hash")
            != row["authorization_receipt_hash"]
            or authorization["execution_lease_id"] != row["execution_lease_id"]
            or audit is None
            or tuple(audit) != (
                "research.attempt-dispatch-authorization.v1",
                canonical_hash(payload), proof.get("key_id"), row["authorized_at"],
            )
        ):
            raise ResearchError(
                "research.attempt_execute_authority_invalid",
                "Attempt dispatch authorization history or Audit changed",
            )
        try:
            _verify_canonical_audit_anchor(
                payload,
                purpose="research.attempt-dispatch-authorization.v1",
                key_id=str(proof.get("key_id") or ""),
                key_fingerprint=str(proof.get("key_fingerprint_sha256") or ""),
                core_connection=self.conn,
            )
        except ValueError as exc:
            raise ResearchError(
                "research.attempt_execute_authority_invalid",
                "Attempt dispatch authorization Audit chain changed",
            ) from exc
        return {
            "launch_spec": launch_spec,
            "launch_spec_hash": row["launch_spec_hash"],
            "snapshot": dict(row),
            "authorization": dict(authorization),
            "authorization_receipt": authorization_receipt,
            "dispatch_authorization_receipt": receipt,
            "execution_lease_id": row["execution_lease_id"],
            "gateway_audience": row["gateway_audience"],
            "gateway_origin_hash": row["gateway_origin_hash"],
            "gateway_signer_key_id": row["gateway_signer_key_id"],
            "gateway_signer_fingerprint": row["gateway_signer_fingerprint"],
        }

    def find_attempt_dispatch_authorization(
        self,
        *,
        refs: CoreRefs,
        operation_request_hash: str,
        attempt_id: str,
        gateway_audience: str,
        gateway_origin_hash: str,
        gateway_signer_key_id: str,
        gateway_signer_fingerprint: str,
    ) -> Mapping[str, Any] | None:
        """Read an already frozen launch without creating or consuming authority."""

        _require_lower_sha256(operation_request_hash, "Attempt execution request hash")
        row = self.conn.execute(
            """SELECT *
               FROM template_core_research_attempt_dispatch_authorizations_v1
               WHERE operation_request_hash=?""",
            (operation_request_hash,),
        ).fetchone()
        if row is None:
            return None
        return self._read_attempt_dispatch_authorization(
            row,
            refs=refs,
            attempt_id=attempt_id,
            gateway_audience=gateway_audience,
            gateway_origin_hash=gateway_origin_hash,
            gateway_signer_key_id=gateway_signer_key_id,
            gateway_signer_fingerprint=gateway_signer_fingerprint,
        )

    def get_attempt_execution_authority(
        self,
        *,
        refs: CoreRefs,
        operation_request_hash: str,
        attempt_id: str,
    ) -> Mapping[str, Any]:
        """Read the exact Core authority required to account for a dispatch."""

        _require_lower_sha256(operation_request_hash, "Attempt execution request hash")
        if _RESEARCH_SAFE_ID.fullmatch(attempt_id) is None:
            raise ResearchError(
                "research.attempt_execute_authority_invalid",
                "Attempt execution id is invalid",
            )
        operation = self.conn.execute(
            """SELECT * FROM template_research_operations_v1
               WHERE request_hash=? AND workspace_id=? AND project_id=?
                 AND run_id=? AND operation='attempts/execute'""",
            (
                operation_request_hash, refs.workspace_id, refs.project_id,
                refs.run_id,
            ),
        ).fetchone()
        if operation is None or operation["status"] not in {
            "executing", "reconciling", "committed",
        }:
            raise ResearchError(
                "research.attempt_execute_authority_invalid",
                "Attempt execution has no exact durable Core operation intent",
            )
        try:
            operation_request = json.loads(operation["request_json"])
        except (TypeError, ValueError, json.JSONDecodeError) as exc:
            raise ResearchError(
                "research.attempt_execute_authority_invalid",
                "Attempt execution operation intent is not canonical",
            ) from exc
        expected_scope = {
            "operation": "attempts/execute",
            **{field: getattr(refs, field) for field in refs.__dataclass_fields__},
        }
        body = dict(operation_request.get("body") or {})
        if (
            not isinstance(operation_request, Mapping)
            or _json(operation_request) != operation["request_json"]
            or canonical_hash(operation_request) != operation_request_hash
            or any(operation_request.get(key) != value for key, value in expected_scope.items())
            or set(body) != {
                "idempotency_key", "requested_at", "attempt_id",
                "prepared_action_id", "approval_id",
            }
            or body.get("attempt_id") != attempt_id
            or body.get("idempotency_key") != operation["idempotency_key"]
        ):
            raise ResearchError(
                "research.attempt_execute_authority_invalid",
                "Attempt execution operation scope or body changed",
            )
        attempt_row = self.conn.execute(
            """SELECT * FROM template_domain_records_v1
               WHERE workspace_id=? AND project_id=? AND namespace='research_lab'
                 AND kind='job_attempt' AND record_id=?""",
            (refs.workspace_id, refs.project_id, attempt_id),
        ).fetchone()
        if attempt_row is None:
            raise ResearchError(
                "research.attempt_execute_authority_invalid",
                "Attempt execution has no exact JobAttempt",
            )
        self._validate_domain_record_history_v1(attempt_row)
        attempt = _verified_stored_record(attempt_row)
        trial_id = str(attempt.get("trial_id") or "")
        target_id = str(attempt.get("compute_target_id") or "")
        executor = str(attempt.get("executor") or "")
        trial_row = self.conn.execute(
            """SELECT * FROM template_domain_records_v1
               WHERE workspace_id=? AND project_id=? AND namespace='research_lab'
                 AND kind='trial' AND record_id=?""",
            (refs.workspace_id, refs.project_id, trial_id),
        ).fetchone()
        target = self.conn.execute(
            """SELECT * FROM template_core_research_compute_targets_v1
               WHERE workspace_id=? AND project_id=? AND compute_target_id=?""",
            (refs.workspace_id, refs.project_id, target_id),
        ).fetchone()
        authorization = self.conn.execute(
            """SELECT * FROM template_core_research_execution_authorizations_v1
               WHERE workspace_id=? AND request_hash=?""",
            (refs.workspace_id, operation_request_hash),
        ).fetchone()
        if trial_row is None or target is None or authorization is None:
            raise ResearchError(
                "research.attempt_execute_authority_invalid",
                "Attempt, Trial, ComputeTarget or execution authority is missing",
            )
        self._validate_domain_record_history_v1(trial_row)
        trial = _verified_stored_record(trial_row)
        authorization_receipt = self._verify_execution_authorization_receipt(
            authorization,
        )
        expected_tool = {
            "local": "research_lab.tool.local_execute",
            "ssh": "research_lab.tool.ssh_execute",
            "slurm": "research_lab.tool.slurm_execute",
        }.get(executor)
        if (
            attempt.get("job_attempt_id") != attempt_id
            or attempt.get("workspace_id") != refs.workspace_id
            or attempt.get("project_id") != refs.project_id
            or attempt.get("task_id") != refs.task_id
            or attempt.get("run_id") != refs.run_id
            or _RESEARCH_SAFE_ID.fullmatch(trial_id) is None
            or _RESEARCH_SAFE_ID.fullmatch(target_id) is None
            or trial.get("trial_id") != trial_id
            or trial.get("active_attempt_id") != attempt_id
            or trial.get("state") != TrialState.RUNNING.value
            or target["status"] != "active"
            or target["executor"] != executor
            or expected_tool is None
            or authorization["tool_id"] != expected_tool
            or authorization["prepared_action_id"] != body.get("prepared_action_id")
            or authorization["approval_id"] != body.get("approval_id")
            or any(
                authorization[field] != getattr(refs, field)
                for field in refs.__dataclass_fields__
            )
        ):
            raise ResearchError(
                "research.attempt_execute_authority_invalid",
                "Attempt execution Core authority changed its exact scope",
            )
        admission_hash = str(attempt.get("admission_receipt_hash") or "")
        _require_lower_sha256(admission_hash, "Attempt admission receipt hash")
        admission_matches: list[tuple[sqlite3.Row, Mapping[str, Any]]] = []
        for row in self.conn.execute(
            """SELECT * FROM template_core_research_admissions_v1
               WHERE workspace_id=? AND project_id=? AND run_id=?""",
            (refs.workspace_id, refs.project_id, refs.run_id),
        ).fetchall():
            try:
                receipt = json.loads(row["receipt_json"])
            except (TypeError, ValueError, json.JSONDecodeError):
                continue
            if isinstance(receipt, Mapping) and receipt.get("receipt_hash") == admission_hash:
                admission_matches.append((row, receipt))
        if len(admission_matches) != 1:
            raise ResearchError(
                "research.attempt_execute_authority_invalid",
                "Attempt admission receipt is missing or ambiguous",
            )
        admission_row, admission_receipt = admission_matches[0]
        admission_request = {
            "workspace_id": refs.workspace_id,
            "project_id": refs.project_id,
            "task_id": refs.task_id,
            "plan_id": refs.plan_id,
            "run_id": refs.run_id,
            "executor": executor,
            "compute_target_id": target_id,
            "trial_id": trial_id,
            "attempt_number": attempt.get("attempt_number"),
        }
        admission = require_core_receipt(
            admission_receipt,
            trust=self.receipt_verifier,
            purpose="research.attempt-admission/v1",
            bindings={
                **admission_request,
                "request_hash": canonical_hash(admission_request),
                "decision": "allow",
                "target_verified": True,
                "budget_allowed": True,
                "concurrency_allowed": True,
                "retry_allowed": True,
                "approval_satisfied": True,
                "policy_configured_at": target["configured_at"],
            },
        )
        if admission_row["decision"] != "allow":
            raise ResearchError(
                "research.attempt_execute_authority_invalid",
                "Attempt admission is not an allow decision",
            )
        return {
            "operation": dict(operation),
            "operation_request": dict(operation_request),
            "operation_body": body,
            "attempt": attempt,
            "trial": trial,
            "compute_target": dict(target),
            "admission": admission,
            "admission_receipt": admission_receipt,
            "authorization": dict(authorization),
            "authorization_receipt": authorization_receipt,
        }

    def _verify_attempt_dispatch_receipt(
        self,
        *,
        refs: CoreRefs,
        operation_request_hash: str,
        body: Mapping[str, Any],
        stage: Mapping[str, Any],
        launch_authority: Mapping[str, Any],
    ) -> None:
        """Verify one exact, independently signed gateway dispatch envelope."""

        dispatch_receipt = stage.get("execution_dispatch_receipt")
        dispatch_payload = dict(
            dispatch_receipt.get("payload") or {}
            if isinstance(dispatch_receipt, Mapping) else {}
        )
        dispatch_expected = {
            "schema_version": "research-execution-dispatch/v1",
            "operation_request_hash": operation_request_hash,
            **{field: getattr(refs, field) for field in refs.__dataclass_fields__},
            "idempotency_key": body["idempotency_key"],
            "requested_at": body["requested_at"],
            "attempt_id": body["attempt_id"],
            "prepared_action_id": body["prepared_action_id"],
            "approval_id": body["approval_id"],
            "dispatch_id": stage["dispatch_id"],
            "execution_id": stage["execution_id"],
            "executor": stage["executor"],
            "compute_target_id": stage["compute_target_id"],
            "dispatch_state": "accepted",
            "dispatched_at": stage["dispatched_at"],
            "authorization_receipt_hash": stage["authorization_receipt_hash"],
            "launch_spec_hash": launch_authority["launch_spec_hash"],
            "dispatch_authorization_receipt_hash": launch_authority[
                "dispatch_authorization_receipt"
            ]["receipt_hash"],
            "authority": "research_execution_gateway",
            "durably_observed": True,
            "external_side_effects_performed": True,
            "audit_id": stage["execution_gateway_audit_id"],
        }
        proof = dict(
            dispatch_receipt.get("proof") or {}
            if isinstance(dispatch_receipt, Mapping) else {}
        )
        if (
            self.receipt_verifier is None
            or set(dispatch_payload) != set(dispatch_expected)
            or any(dispatch_payload.get(key) != value for key, value in dispatch_expected.items())
            or stage.get("dispatch_state") != "accepted"
            or stage.get("execution_gateway_authority") != "research_execution_gateway"
            or stage.get("dispatch_durably_observed") is not True
            or stage.get("external_side_effects_performed") is not True
            or not isinstance(dispatch_receipt, Mapping)
            or dispatch_receipt.get("receipt_hash") != stage.get("execution_dispatch_receipt_hash")
            or proof.get("key_id") == getattr(self.issuer, "key_id", None)
            or proof.get("key_fingerprint_sha256")
            == getattr(self.issuer, "public_key_fingerprint", None)
            or proof.get("key_id")
            != launch_authority.get("gateway_signer_key_id")
            or proof.get("key_fingerprint_sha256")
            != launch_authority.get("gateway_signer_fingerprint")
        ):
            raise ResearchError(
                "research.attempt_execute_dispatch_untrusted",
                "Attempt dispatch lacks independent signed gateway authority",
            )
        try:
            if (
                set(dispatch_receipt) != {"payload", "proof", "receipt_hash"}
                or set(proof) != {
                    "algorithm", "key_id", "key_fingerprint_sha256", "purpose",
                    "payload_sha256", "value",
                }
                or proof.get("algorithm") != "ed25519"
                or proof.get("purpose") != "research.execution-dispatch.v1"
                or proof.get("payload_sha256") != canonical_hash(dispatch_payload)
                or dispatch_receipt.get("receipt_hash") != canonical_hash({
                    "payload": dispatch_payload, "proof": proof,
                })
            ):
                raise ValueError("dispatch envelope is not canonical")
            verification = self.receipt_verifier.verify(
                dispatch_payload,
                proof,
                purpose="research.execution-dispatch.v1",
                expected_bindings=dispatch_expected,
            )
            if (
                verification.get("verified") is not True
                or verification.get("purpose") != "research.execution-dispatch.v1"
                or verification.get("key_id") != proof.get("key_id")
                or verification.get("key_fingerprint_sha256")
                != proof.get("key_fingerprint_sha256")
                or verification.get("revocation_checked") is not True
                or re.fullmatch(
                    r"[0-9a-f]{64}", str(verification.get("trust_store_hash") or "")
                ) is None
                or re.fullmatch(
                    r"[0-9a-f]{64}",
                    str(verification.get("verification_receipt_hash") or ""),
                ) is None
            ):
                raise ValueError("dispatch verification omitted trust bindings")
        except Exception as exc:
            raise ResearchError(
                "research.attempt_execute_dispatch_untrusted",
                "Attempt dispatch signature or trust epoch is invalid",
            ) from exc

    def finalize_attempt_dispatch_once(
        self,
        *,
        refs: CoreRefs,
        operation_request_hash: str,
        staged_dispatch: Mapping[str, Any],
    ) -> Mapping[str, Any]:
        """Commit a verified dispatch and both legal Attempt edges atomically."""

        if not self.conn.in_transaction:
            raise RuntimeError(
                "Attempt dispatch finalization requires the outer Core transaction"
            )
        _require_lower_sha256(operation_request_hash, "Attempt execution request hash")
        stage = json.loads(_json(staged_dispatch))
        if set(stage) != _RESEARCH_ATTEMPT_EXECUTION_STAGE_FIELDS:
            raise ResearchError(
                "research.attempt_execute_dispatch_untrusted",
                "Attempt dispatch stage is not the exact v1 schema",
            )
        prior = self.conn.execute(
            """SELECT * FROM template_core_research_attempt_execution_commits_v1
               WHERE operation_request_hash=?""",
            (operation_request_hash,),
        ).fetchone()
        if prior is not None:
            operation = self.conn.execute(
                """SELECT * FROM template_research_operations_v1
                   WHERE request_hash=? AND workspace_id=? AND project_id=?
                     AND run_id=? AND operation='attempts/execute'""",
                (
                    operation_request_hash, refs.workspace_id, refs.project_id,
                    refs.run_id,
                ),
            ).fetchone()
            if (
                operation is None
                or operation["status"] not in {"executing", "reconciling", "committed"}
                or operation["staged_result_json"] != _json(stage)
                or operation["staged_result_hash"] != canonical_hash(stage)
            ):
                raise ResearchError(
                    "research.attempt_execute_dispatch_untrusted",
                    "Attempt dispatch is not the exact durable Core stage",
                )
            self._verify_attempt_dispatch_receipt(
                refs=refs,
                operation_request_hash=operation_request_hash,
                body={
                    field: prior[field]
                    for field in (
                        "idempotency_key", "requested_at", "attempt_id",
                        "prepared_action_id", "approval_id",
                    )
                },
                stage=stage,
                launch_authority=self._read_attempt_dispatch_authorization(
                    self.conn.execute(
                        """SELECT * FROM
                           template_core_research_attempt_dispatch_authorizations_v1
                           WHERE operation_request_hash=?""",
                        (operation_request_hash,),
                    ).fetchone(),
                    refs=refs,
                    attempt_id=stage["attempt_id"],
                ),
            )
            if any(
                prior[field] != value
                for field, value in {
                    "attempt_id": stage["attempt_id"],
                    "dispatch_id": stage["dispatch_id"],
                    "execution_id": stage["execution_id"],
                    "executor": stage["executor"],
                    "compute_target_id": stage["compute_target_id"],
                    "prepared_action_id": stage["prepared_action_id"],
                    "approval_id": stage["approval_id"],
                    "authorization_receipt_hash": stage["authorization_receipt_hash"],
                    "dispatch_receipt_hash": stage["execution_dispatch_receipt_hash"],
                }.items()
            ):
                raise ResearchError(
                    "research.attempt_execute_replay_conflict",
                    "Attempt execution request is committed to another dispatch",
                )
            return self._read_attempt_execution_commit(prior)
        snapshot_row = self.conn.execute(
            """SELECT *
               FROM template_core_research_attempt_dispatch_authorizations_v1
               WHERE operation_request_hash=?""",
            (operation_request_hash,),
        ).fetchone()
        if snapshot_row is None:
            raise ResearchError(
                "research.attempt_execute_authority_invalid",
                "Attempt dispatch has no immutable pre-effect launch authorization",
            )
        authority = self._read_attempt_dispatch_authorization(
            snapshot_row,
            refs=refs,
            attempt_id=str(stage.get("attempt_id") or ""),
        )
        launch_spec = authority["launch_spec"]
        operation_row = self.conn.execute(
            """SELECT * FROM template_research_operations_v1
               WHERE request_hash=? AND workspace_id=? AND project_id=?
                 AND run_id=? AND operation='attempts/execute'""",
            (
                operation_request_hash, refs.workspace_id, refs.project_id,
                refs.run_id,
            ),
        ).fetchone()
        attempt_row = self.conn.execute(
            """SELECT * FROM template_domain_records_v1
               WHERE workspace_id=? AND project_id=? AND namespace='research_lab'
                 AND kind='job_attempt' AND record_id=?""",
            (refs.workspace_id, refs.project_id, stage["attempt_id"]),
        ).fetchone()
        trial_row = self.conn.execute(
            """SELECT * FROM template_domain_records_v1
               WHERE workspace_id=? AND project_id=? AND namespace='research_lab'
                 AND kind='trial' AND record_id=?""",
            (refs.workspace_id, refs.project_id, launch_spec["trial_id"]),
        ).fetchone()
        if operation_row is None or attempt_row is None or trial_row is None:
            raise ResearchError(
                "research.attempt_execute_authority_invalid",
                "Attempt dispatch lost its durable operation or domain records",
            )
        operation = dict(operation_row)
        body = {
            field: launch_spec[field]
            for field in (
                "idempotency_key", "requested_at", "attempt_id",
                "prepared_action_id", "approval_id",
            )
        }
        self._validate_domain_record_history_v1(attempt_row)
        self._validate_domain_record_history_v1(trial_row)
        attempt = _verified_stored_record(attempt_row)
        trial = _verified_stored_record(trial_row)
        if (
            operation.get("staged_result_json") != _json(stage)
            or operation.get("staged_result_hash") != canonical_hash(stage)
        ):
            raise ResearchError(
                "research.attempt_execute_dispatch_untrusted",
                "Attempt dispatch is not the exact durable Core stage",
            )
        self._verify_attempt_dispatch_receipt(
            refs=refs,
            operation_request_hash=operation_request_hash,
            body=body,
            stage=stage,
            launch_authority=authority,
        )
        if (
            authority["authorization_receipt"].get("receipt_hash")
            != stage.get("authorization_receipt_hash")
            or stage.get("executor") != launch_spec.get("executor")
            or stage.get("compute_target_id") != launch_spec.get("compute_target_id")
            or attempt.get("version") != launch_spec.get("attempt_version")
            or trial.get("version") != launch_spec.get("trial_version")
            or canonical_hash({key: value for key, value in attempt.items() if key != "version"})
            != launch_spec.get("attempt_value_hash")
            or canonical_hash({key: value for key, value in trial.items() if key != "version"})
            != launch_spec.get("trial_value_hash")
        ):
            raise ResearchError(
                "research.attempt_execute_authority_invalid",
                "Attempt dispatch changed its admission or authorization",
            )
        if attempt.get("state") != JobAttemptState.PREPARED.value:
            raise ResearchError(
                "research.attempt_execute_authority_invalid",
                "Attempt execution is not in the prepared state",
            )
        transition_attempt(str(attempt["state"]), JobAttemptState.SUBMITTED.value)
        transition_attempt(JobAttemptState.SUBMITTED.value, JobAttemptState.RUNNING.value)
        committed_at = _utc_now()
        attempt_version = int(attempt["version"])
        trial_version = int(trial["version"])
        execution_receipt = self.issuer.issue_audited(
            self.conn,
            {
                "workspace_id": refs.workspace_id, "project_id": refs.project_id,
                "task_id": refs.task_id, "plan_id": refs.plan_id,
                "run_id": refs.run_id, "actor_id": refs.actor_id,
                "attempt_id": stage["attempt_id"], "trial_id": attempt["trial_id"],
                "executor": stage["executor"],
                "compute_target_id": stage["compute_target_id"],
                "operation": "reconcile", "state": JobAttemptState.RUNNING.value,
                "request_hash": operation_request_hash,
                "authorization_receipt_hash": stage["authorization_receipt_hash"],
                "admission_receipt_hash": attempt["admission_receipt_hash"],
                "dispatch_id": stage["dispatch_id"],
                "execution_id": stage["execution_id"],
                "dispatch_receipt_hash": stage["execution_dispatch_receipt_hash"],
                "attempt_version": attempt_version + 2,
                "trial_version": trial_version + 1,
                "committed_at": committed_at,
            },
            purpose="research.execution-receipt.v1",
            created_at=committed_at,
        )
        base_attempt = {key: value for key, value in attempt.items() if key != "version"}
        submitted = {
            **base_attempt, "state": JobAttemptState.SUBMITTED.value,
            "dispatch_id": stage["dispatch_id"], "execution_id": stage["execution_id"],
            "authorization_receipt_hash": stage["authorization_receipt_hash"],
            "execution_dispatch_receipt_hash": stage["execution_dispatch_receipt_hash"],
            "updated_at": committed_at,
            "idempotency_key": f"research_lab:attempt_submit:{operation_request_hash}",
        }
        running = {
            **submitted, "state": JobAttemptState.RUNNING.value,
            "executor_receipt": dict(execution_receipt), "heartbeat_at": committed_at,
            "idempotency_key": f"research_lab:attempt_running:{operation_request_hash}",
        }
        advanced_trial = {
            **{key: value for key, value in trial.items() if key != "version"},
            "state": TrialState.RUNNING.value, "active_attempt_id": stage["attempt_id"],
            "last_execution_id": stage["execution_id"],
            "last_dispatch_receipt_hash": stage["execution_dispatch_receipt_hash"],
            "updated_at": committed_at,
            "idempotency_key": f"research_lab:trial_attempt_running:{operation_request_hash}",
        }
        event_ids = tuple(
            "evt_" + canonical_hash({"request_hash": operation_request_hash, "edge": edge})[:20]
            for edge in ("submitted", "running", "trial")
        )
        actor_type = (
            "agent"
            if self.conn.execute(
                "SELECT 1 FROM agents WHERE agent_id=?", (refs.actor_id,),
            ).fetchone() is not None
            else "user"
        )
        def make_event(event_id: str, event_type: str, sequence: int, payload: Mapping[str, Any]):
            return {
                "event_id": event_id, "event_type": f"research_lab.{event_type}",
                "schema_version": "template-event/v1", "workspace_id": refs.workspace_id,
                "project_id": refs.project_id, "template_id": "research_lab",
                "profile_id": None, "task_id": refs.task_id, "run_id": refs.run_id,
                "actor": {"type": actor_type, "id": refs.actor_id},
                "occurred_at": committed_at,
                "idempotency_key": f"{operation_request_hash}:{sequence}",
                "correlation_id": refs.run_id, "sequence": sequence,
                "payload": dict(payload),
                "evidence_refs": [stage["execution_dispatch_receipt_hash"]],
            }
        events = (
            make_event(event_ids[0], "attempt.submitted", 0, {
                "attempt_id": stage["attempt_id"], "dispatch_id": stage["dispatch_id"],
                "state": JobAttemptState.SUBMITTED.value}),
            make_event(event_ids[1], "attempt.running", 1, {
                "attempt_id": stage["attempt_id"], "execution_id": stage["execution_id"],
                "state": JobAttemptState.RUNNING.value,
                "execution_receipt_hash": execution_receipt["receipt_hash"]}),
            make_event(event_ids[2], "trial.attempt_running", 2, {
                "trial_id": attempt["trial_id"], "attempt_id": stage["attempt_id"],
                "state": TrialState.RUNNING.value}),
        )
        event_hashes = tuple(canonical_hash(event) for event in events)
        transaction = self.transact_domain_records_and_events(
            namespace="research_lab", workspace_id=refs.workspace_id,
            operations=(
                {"kind": "job_attempt", "record_id": stage["attempt_id"],
                 "expected_version": attempt_version, "value": submitted},
                {"kind": "job_attempt", "record_id": stage["attempt_id"],
                 "expected_version": attempt_version + 1, "value": running},
                {"kind": "trial", "record_id": attempt["trial_id"],
                 "expected_version": trial_version, "value": advanced_trial},
            ),
            events=events,
        )
        if len(transaction["records"]) != 3 or len(transaction["events"]) != 3:
            raise ResearchError(
                "research.attempt_execute_commit_invalid",
                "Attempt execution transaction readback cardinality changed",
            )
        self.finalize_execution_authorization(
            refs=refs,
            execution_lease_id=str(
                authority["authorization"]["execution_lease_id"]
            ),
            request_hash=operation_request_hash,
            outcome="completed",
            provider_side_effect_id=str(stage["execution_id"]),
            result_summary=(
                "Attempt dispatch accepted and Core domain state advanced to running"
            ),
        )
        attempt_row = self.conn.execute(
            """SELECT * FROM template_domain_records_v1 WHERE workspace_id=?
               AND project_id=? AND namespace='research_lab' AND kind='job_attempt'
               AND record_id=?""",
            (refs.workspace_id, refs.project_id, stage["attempt_id"]),
        ).fetchone()
        trial_row = self.conn.execute(
            """SELECT * FROM template_domain_records_v1 WHERE workspace_id=?
               AND project_id=? AND namespace='research_lab' AND kind='trial'
               AND record_id=?""",
            (refs.workspace_id, refs.project_id, attempt["trial_id"]),
        ).fetchone()
        attempt_history = self.conn.execute(
            """SELECT history_hash FROM template_domain_record_history_v1
               WHERE workspace_id=? AND project_id=? AND namespace='research_lab'
                 AND kind='job_attempt' AND record_id=? AND version=?""",
            (refs.workspace_id, refs.project_id, stage["attempt_id"], attempt_version + 2),
        ).fetchone()
        trial_history = self.conn.execute(
            """SELECT history_hash FROM template_domain_record_history_v1
               WHERE workspace_id=? AND project_id=? AND namespace='research_lab'
                 AND kind='trial' AND record_id=? AND version=?""",
            (refs.workspace_id, refs.project_id, attempt["trial_id"], trial_version + 1),
        ).fetchone()
        if any(value is None for value in (attempt_row, trial_row, attempt_history, trial_history)):
            raise ResearchError(
                "research.attempt_execute_commit_invalid",
                "Attempt execution lost its exact Core readback",
            )
        audit_id = str(execution_receipt["payload"]["audit_id"])
        self.conn.execute(
            """INSERT INTO template_core_research_attempt_execution_commits_v1(
                   operation_request_hash,workspace_id,project_id,task_id,plan_id,
                   run_id,actor_id,idempotency_key,requested_at,attempt_id,
                   prepared_action_id,approval_id,dispatch_id,execution_id,executor,
                   compute_target_id,trial_id,attempt_state,attempt_version,
                   attempt_value_hash,attempt_history_hash,trial_version,
                   trial_value_hash,trial_history_hash,submitted_event_id,
                   submitted_event_hash,running_event_id,running_event_hash,
                   trial_event_id,trial_event_hash,dispatch_receipt_hash,
                   authorization_receipt_hash,execution_receipt_hash,audit_id,
                   receipt_json,committed_at
               ) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
            (
                operation_request_hash, refs.workspace_id, refs.project_id,
                refs.task_id, refs.plan_id, refs.run_id, refs.actor_id,
                body["idempotency_key"], body["requested_at"], stage["attempt_id"],
                body["prepared_action_id"], body["approval_id"], stage["dispatch_id"],
                stage["execution_id"], stage["executor"], stage["compute_target_id"],
                attempt["trial_id"], JobAttemptState.RUNNING.value, attempt_version + 2,
                attempt_row["value_hash"], attempt_history["history_hash"],
                trial_version + 1, trial_row["value_hash"], trial_history["history_hash"],
                event_ids[0], event_hashes[0], event_ids[1], event_hashes[1],
                event_ids[2], event_hashes[2], stage["execution_dispatch_receipt_hash"],
                stage["authorization_receipt_hash"], execution_receipt["receipt_hash"],
                audit_id, _json(execution_receipt), committed_at,
            ),
        )
        committed = self.conn.execute(
            """SELECT * FROM template_core_research_attempt_execution_commits_v1
               WHERE operation_request_hash=?""",
            (operation_request_hash,),
        ).fetchone()
        if committed is None:
            raise ResearchError(
                "research.attempt_execute_commit_invalid",
                "Attempt execution commit ledger readback is missing",
            )
        return self._read_attempt_execution_commit(committed)

    def find_committed_attempt_execution_by_request_hash(
        self, *, refs: CoreRefs, operation_request_hash: str,
    ) -> Mapping[str, Any] | None:
        _require_lower_sha256(operation_request_hash, "Attempt execution request hash")
        row = self.conn.execute(
            """SELECT * FROM template_core_research_attempt_execution_commits_v1
               WHERE operation_request_hash=? AND workspace_id=? AND project_id=?
                 AND task_id=? AND plan_id=? AND run_id=? AND actor_id=?""",
            (operation_request_hash, refs.workspace_id, refs.project_id, refs.task_id,
             refs.plan_id, refs.run_id, refs.actor_id),
        ).fetchone()
        return None if row is None else self._read_attempt_execution_commit(row)

    def _read_attempt_execution_commit(self, row: sqlite3.Row) -> Mapping[str, Any]:
        try:
            receipt = json.loads(row["receipt_json"])
        except (TypeError, ValueError, json.JSONDecodeError) as exc:
            raise ResearchError(
                "research.attempt_execute_commit_invalid",
                "Attempt execution receipt is not canonical",
            ) from exc
        payload = dict(receipt.get("payload") or {})
        proof = dict(receipt.get("proof") or {})
        bindings = {
            "workspace_id": row["workspace_id"], "project_id": row["project_id"],
            "task_id": row["task_id"], "plan_id": row["plan_id"],
            "run_id": row["run_id"], "actor_id": row["actor_id"],
            "attempt_id": row["attempt_id"], "trial_id": row["trial_id"],
            "executor": row["executor"], "compute_target_id": row["compute_target_id"],
            "operation": "reconcile", "state": JobAttemptState.RUNNING.value,
            "request_hash": row["operation_request_hash"],
            "authorization_receipt_hash": row["authorization_receipt_hash"],
            "dispatch_id": row["dispatch_id"], "execution_id": row["execution_id"],
            "dispatch_receipt_hash": row["dispatch_receipt_hash"],
            "attempt_version": row["attempt_version"],
            "trial_version": row["trial_version"],
            "committed_at": row["committed_at"], "audit_id": row["audit_id"],
            "authority": "mis_core",
            "issuer_key_id": proof.get("key_id"),
            "issuer_key_fingerprint": proof.get("key_fingerprint_sha256"),
        }
        if (
            _json(receipt) != row["receipt_json"]
            or receipt.get("receipt_hash") != row["execution_receipt_hash"]
            or set(payload) != set(bindings) | {"admission_receipt_hash"}
            or any(payload.get(key) != value for key, value in bindings.items())
        ):
            raise ResearchError(
                "research.attempt_execute_commit_invalid",
                "Attempt execution receipt binding changed",
            )
        require_core_receipt(
            receipt, trust=self.receipt_verifier,
            purpose="research.execution-receipt/v1", bindings=bindings,
        )
        audit = self.conn.execute(
            """SELECT purpose,payload_hash,key_id,created_at
               FROM template_core_receipt_audit_v1 WHERE audit_id=?""",
            (row["audit_id"],),
        ).fetchone()
        attempt_history = self.conn.execute(
            """SELECT value_hash,history_hash FROM template_domain_record_history_v1
               WHERE workspace_id=? AND project_id=? AND namespace='research_lab'
                 AND kind='job_attempt' AND record_id=? AND version=?""",
            (row["workspace_id"], row["project_id"], row["attempt_id"], row["attempt_version"]),
        ).fetchone()
        trial_history = self.conn.execute(
            """SELECT value_hash,history_hash FROM template_domain_record_history_v1
               WHERE workspace_id=? AND project_id=? AND namespace='research_lab'
                 AND kind='trial' AND record_id=? AND version=?""",
            (row["workspace_id"], row["project_id"], row["trial_id"], row["trial_version"]),
        ).fetchone()
        event_ids = (row["submitted_event_id"], row["running_event_id"], row["trial_event_id"])
        event_hashes = {
            row["submitted_event_id"]: row["submitted_event_hash"],
            row["running_event_id"]: row["running_event_hash"],
            row["trial_event_id"]: row["trial_event_hash"],
        }
        events = self.conn.execute(
            f"""SELECT event_id,event_json,event_hash FROM template_domain_outbox_v1
                WHERE event_id IN ({','.join('?' for _ in event_ids)})""",
            event_ids,
        ).fetchall()
        authorization = self.conn.execute(
            """SELECT execution_lease_id,prepared_action_id
               FROM template_core_research_execution_authorizations_v1
               WHERE workspace_id=? AND request_hash=?""",
            (row["workspace_id"], row["operation_request_hash"]),
        ).fetchone()
        lease = None if authorization is None else self.conn.execute(
            """SELECT status,completed_at FROM prepared_action_execution_leases
               WHERE lease_id=? AND action_id=?""",
            (authorization["execution_lease_id"], authorization["prepared_action_id"]),
        ).fetchone()
        action = self.conn.execute(
            """SELECT status,consumed_at,provider_side_effect_id,result_summary
               FROM prepared_actions WHERE action_id=?""",
            (row["prepared_action_id"],),
        ).fetchone()
        if (
            audit is None
            or tuple(audit) != ("research.execution-receipt.v1", canonical_hash(payload),
                                proof.get("key_id"), row["committed_at"])
            or attempt_history is None
            or tuple(attempt_history) != (row["attempt_value_hash"], row["attempt_history_hash"])
            or trial_history is None
            or tuple(trial_history) != (row["trial_value_hash"], row["trial_history_hash"])
            or len(events) != 3 or {item["event_id"] for item in events} != set(event_ids)
            or any(item["event_hash"] != event_hashes[item["event_id"]] for item in events)
            or any(canonical_hash(json.loads(item["event_json"])) != item["event_hash"] for item in events)
            or authorization is None or lease is None or action is None
            or lease["status"] != "completed" or not lease["completed_at"]
            or action["status"] != "consumed" or not action["consumed_at"]
            or action["provider_side_effect_id"] != row["execution_id"]
            or action["result_summary"]
            != "Attempt dispatch accepted and Core domain state advanced to running"
        ):
            raise ResearchError(
                "research.attempt_execute_commit_invalid",
                "Attempt execution history, outbox or Audit readback changed",
            )
        return {
            "schema_version": "research-attempt-execution-commit/v1",
            "operation_request_hash": row["operation_request_hash"],
            **{field: row[field] for field in (
                "workspace_id", "project_id", "task_id", "plan_id", "run_id",
                "actor_id", "idempotency_key", "requested_at", "attempt_id",
                "prepared_action_id", "approval_id", "dispatch_id", "execution_id",
                "executor", "compute_target_id", "attempt_state", "attempt_version",
                "dispatch_receipt_hash", "authorization_receipt_hash",
                "execution_receipt_hash")},
            "domain_transition_committed": True, "audit_id": row["audit_id"],
            "authority": "mis_core", "committed": True,
            "committed_at": row["committed_at"],
            "external_side_effects_performed": True,
        }

    def get_domain_record(
        self,
        *,
        namespace: str,
        kind: str,
        record_id: str,
        workspace_id: str,
        project_id: str,
    ) -> Mapping[str, Any] | None:
        row = self.conn.execute(
            """SELECT value_json,value_hash,version FROM template_domain_records_v1
               WHERE workspace_id=? AND project_id=? AND namespace=?
                 AND kind=? AND record_id=?""",
            (workspace_id, project_id, namespace, kind, record_id),
        ).fetchone()
        if row is None:
            return None
        return _verified_stored_record(row)

    def list_domain_records(
        self,
        *,
        namespace: str,
        kind: str,
        workspace_id: str,
        project_id: str,
        filters: Mapping[str, Any],
    ) -> Sequence[Mapping[str, Any]]:
        rows = self.conn.execute(
            """SELECT value_json,value_hash,version FROM template_domain_records_v1
               WHERE workspace_id=? AND project_id=? AND namespace=? AND kind=?
               ORDER BY record_id""",
            (workspace_id, project_id, namespace, kind),
        ).fetchall()
        values = [
            _verified_stored_record(row)
            for row in rows
        ]
        return tuple(
            value
            for value in values
            if (filters.get("archived") is True or value.get("archived") is not True)
            and all(value.get(key) == expected for key, expected in filters.items())
        )

    def assert_core_references(
        self, *, workspace_id: str, references: Mapping[str, str]
    ) -> None:
        self._assert_core_references_with_run_statuses(
            workspace_id=workspace_id, references=references,
            allowed_run_statuses={"running", "completed"},
        )

    def assert_cancel_control_references(
        self, *, workspace_id: str, references: Mapping[str, str]
    ) -> None:
        """Validate exact authority while permitting stop control of a live effect."""

        self._assert_core_references_with_run_statuses(
            workspace_id=workspace_id, references=references,
            allowed_run_statuses={
                "running", "waiting_approval", "blocked", "completed",
                "failed", "canceled",
            },
        )

    def _assert_core_references_with_run_statuses(
        self,
        *,
        workspace_id: str,
        references: Mapping[str, str],
        allowed_run_statuses: set[str],
    ) -> None:
        refs = CoreRefs(
            workspace_id,
            str(references["project_id"]),
            str(references["task_id"]),
            str(references["plan_id"]),
            str(references["run_id"]),
            str(references["actor_id"]),
        )
        project = self.conn.execute(
            """SELECT 1 FROM template_core_projects_v1
               WHERE workspace_id=? AND project_id=? AND status='active'""",
            (refs.workspace_id, refs.project_id),
        ).fetchone()
        task = self.conn.execute(
            "SELECT workspace_id FROM tasks WHERE task_id=?",
            (refs.task_id,),
        ).fetchone()
        plan = self.conn.execute(
            "SELECT workspace_id,task_id,run_id,agent_id,status FROM agent_plans WHERE plan_id=?",
            (refs.plan_id,),
        ).fetchone()
        run = self.conn.execute(
            "SELECT workspace_id,task_id,agent_id,agent_plan_id,status FROM runs WHERE run_id=?",
            (refs.run_id,),
        ).fetchone()
        actor_agent = self.conn.execute(
            "SELECT 1 FROM agents WHERE agent_id=?", (refs.actor_id,)
        ).fetchone()
        has_human_accounts = self.conn.execute(
            "SELECT 1 FROM sqlite_master WHERE type='table' AND name='human_accounts'"
        ).fetchone() is not None
        actor_user = None
        if not has_human_accounts:
            actor_user = self.conn.execute(
                "SELECT 1 FROM users WHERE user_id=?", (refs.actor_id,)
            ).fetchone()
        actor_human = None
        if has_human_accounts:
            actor_human = self.conn.execute(
                """SELECT 1 FROM human_accounts
                   WHERE account_id=? AND workspace_id=? AND status='active'""",
                (refs.actor_id, refs.workspace_id),
            ).fetchone()
        if (
            project is None
            or task is None
            or plan is None
            or run is None
            or (actor_agent is None and actor_user is None and actor_human is None)
            or task["workspace_id"] != refs.workspace_id
            or plan["workspace_id"] != refs.workspace_id
            or plan["task_id"] != refs.task_id
            or plan["run_id"] not in {None, refs.run_id}
            or plan["status"] != "approved"
            or run["workspace_id"] != refs.workspace_id
            or run["task_id"] != refs.task_id
            or run["agent_plan_id"] != refs.plan_id
            or run["agent_id"] != plan["agent_id"]
            or (actor_agent is not None and refs.actor_id != plan["agent_id"])
            or run["status"] not in allowed_run_statuses
        ):
            raise ValueError("MIS Core reference graph is missing, inactive or inconsistent")

    def transact_domain_records_and_events(
        self,
        *,
        namespace: str,
        workspace_id: str,
        operations: Sequence[Mapping[str, Any]],
        events: Sequence[Mapping[str, Any]],
        runtime_dispatch_authority: Mapping[str, Any] | None = None,
    ) -> Mapping[str, Sequence[Mapping[str, Any]]]:
        if namespace != "research_lab":
            raise ValueError("Research Core adapter refuses another namespace")
        project_ids = {
            str(dict(operation.get("value") or {}).get("project_id") or "")
            for operation in operations
        } | {str(event.get("project_id") or "") for event in events}
        project_ids.discard("")
        if len(project_ids) != 1:
            raise ValueError("Research transaction requires one exact project scope")
        project_id = next(iter(project_ids))
        for operation in operations:
            value = dict(operation.get("value") or {})
            if value.get("workspace_id") != workspace_id or value.get("project_id") != project_id:
                raise ValueError("Research record scope does not match the Core transaction")
        for event in events:
            if (
                event.get("workspace_id") != workspace_id
                or event.get("project_id") != project_id
                or event.get("template_id") != namespace
            ):
                raise ValueError("Research event scope does not match the Core transaction")
        record_receipts: list[Mapping[str, Any]] = []
        event_receipts: list[Mapping[str, Any]] = []
        with self._atomic("research_domain_transaction"):
            project = self.conn.execute(
                """SELECT status FROM template_core_projects_v1
                   WHERE workspace_id=? AND project_id=?""",
                (workspace_id, project_id),
            ).fetchone()
            if (
                project is None
                or project["status"] != "active"
                and not self._verify_runtime_dispatch_domain_authority(
                    workspace_id=workspace_id,
                    project_id=project_id,
                    operations=operations,
                    events=events,
                    authority=runtime_dispatch_authority,
                )
            ):
                raise ValueError("Research project is not registered in MIS Core")
            for operation in operations:
                kind = str(operation["kind"])
                record_id = str(operation["record_id"])
                value = dict(operation["value"])
                value_hash = canonical_hash(value)
                idempotency_key = str(value.get("idempotency_key") or "")
                historical = None
                if idempotency_key:
                    historical = self.conn.execute(
                        """SELECT value_hash,receipt_json
                           FROM template_domain_record_idempotency_v1
                           WHERE workspace_id=? AND project_id=? AND namespace=?
                             AND kind=? AND record_id=? AND idempotency_key=?""",
                        (
                            workspace_id,
                            project_id,
                            namespace,
                            kind,
                            record_id,
                            idempotency_key,
                        ),
                    ).fetchone()
                if historical is not None:
                    if historical["value_hash"] != value_hash:
                        raise ValueError("Research idempotency replay changed the record payload")
                    record_receipts.append(json.loads(historical["receipt_json"]))
                    continue
                existing = self.conn.execute(
                    """SELECT * FROM template_domain_records_v1
                       WHERE workspace_id=? AND project_id=? AND namespace=?
                         AND kind=? AND record_id=?""",
                    (workspace_id, project_id, namespace, kind, record_id),
                ).fetchone()
                if existing is not None:
                    self._validate_domain_record_history_v1(existing)
                current_version = 0 if existing is None else int(existing["version"])
                expected = operation.get("expected_version")
                if expected is not None and int(expected) != current_version:
                    raise ValueError("Research optimistic concurrency conflict")
                version = current_version + 1
                stored = value
                previous_history_hash = "genesis"
                anchor_type = "genesis"
                if current_version:
                    previous_history = self.conn.execute(
                        """SELECT value_hash,history_hash
                           FROM template_domain_record_history_v1
                           WHERE workspace_id=? AND project_id=? AND namespace=?
                             AND kind=? AND record_id=? AND version=?""",
                        (
                            workspace_id,
                            project_id,
                            namespace,
                            kind,
                            record_id,
                            current_version,
                        ),
                    ).fetchone()
                    if (
                        previous_history is None
                        or existing is None
                        or previous_history["value_hash"] != existing["value_hash"]
                    ):
                        raise ValueError(
                            "Research record history is missing or does not bind the current version"
                        )
                    previous_history_hash = str(previous_history["history_hash"])
                    anchor_type = "revision"
                updated_at = _timestamp(stored)
                history_document = {
                    "workspace_id": workspace_id,
                    "project_id": project_id,
                    "namespace": namespace,
                    "kind": kind,
                    "record_id": record_id,
                    "version": version,
                    "anchor_type": anchor_type,
                    "value_json": _json(stored),
                    "value_hash": value_hash,
                    "previous_history_hash": previous_history_hash,
                    "updated_at": updated_at,
                }
                history_hash = canonical_hash(history_document)
                self.conn.execute(
                        """INSERT INTO template_domain_records_v1(
                               workspace_id,project_id,namespace,kind,record_id,
                               version,value_json,value_hash,idempotency_key,updated_at
                           ) VALUES(?,?,?,?,?,?,?,?,?,?)
                           ON CONFLICT(workspace_id,project_id,namespace,kind,record_id)
                           DO UPDATE SET version=excluded.version,
                               value_json=excluded.value_json,value_hash=excluded.value_hash,
                               idempotency_key=excluded.idempotency_key,
                               updated_at=excluded.updated_at""",
                        (
                            workspace_id,
                            project_id,
                            namespace,
                            kind,
                            record_id,
                            version,
                            _json(stored),
                            value_hash,
                            stored.get("idempotency_key"),
                            updated_at,
                        ),
                )
                receipt = self.issuer.issue_audited(
                        self.conn,
                        {
                            "namespace": namespace,
                            "workspace_id": workspace_id,
                            "project_id": project_id,
                            "kind": kind,
                            "record_id": record_id,
                            "value_hash": value_hash,
                            "value": stored,
                            "version": version,
                            "history_anchor_type": anchor_type,
                            "previous_history_hash": previous_history_hash,
                            "history_hash": history_hash,
                            "committed": True,
                        },
                        purpose="research.domain-record-commit.v1",
                        created_at=updated_at,
                    )
                record_receipts.append(receipt)
                self.conn.execute(
                    """INSERT INTO template_domain_record_history_v1(
                           workspace_id,project_id,namespace,kind,record_id,
                           version,anchor_type,value_json,value_hash,
                           previous_history_hash,history_hash,audit_id,receipt_json,
                           updated_at
                       ) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
                    (
                        workspace_id,
                        project_id,
                        namespace,
                        kind,
                        record_id,
                        version,
                        anchor_type,
                        _json(stored),
                        value_hash,
                        previous_history_hash,
                        history_hash,
                        receipt["payload"]["audit_id"],
                        _json(receipt),
                        updated_at,
                    ),
                )
                if idempotency_key:
                    self.conn.execute(
                        """INSERT INTO template_domain_record_idempotency_v1(
                               workspace_id,project_id,namespace,kind,record_id,
                               idempotency_key,value_hash,version,receipt_json
                           ) VALUES(?,?,?,?,?,?,?,?,?)""",
                        (
                            workspace_id,
                            project_id,
                            namespace,
                            kind,
                            record_id,
                            idempotency_key,
                            value_hash,
                            version,
                            _json(receipt),
                        ),
                    )
            for event in events:
                document = dict(event)
                event_id = str(document["event_id"])
                event_hash = canonical_hash(document)
                existing = self.conn.execute(
                    "SELECT event_hash FROM template_domain_outbox_v1 WHERE event_id=?",
                    (event_id,),
                ).fetchone()
                if existing is not None and existing["event_hash"] != event_hash:
                    raise ValueError("Research event id replay changed the event payload")
                if existing is None:
                    self.conn.execute(
                        """INSERT INTO template_domain_outbox_v1(
                               event_id,workspace_id,project_id,namespace,event_hash,
                               event_json,status,created_at
                           ) VALUES(?,?,?,?,?,?,'pending',?)""",
                        (
                            event_id,
                            workspace_id,
                            project_id,
                            namespace,
                            event_hash,
                            _json(document),
                            str(document["occurred_at"]),
                        ),
                    )
                event_receipts.append(
                    self.issuer.issue_audited(
                        self.conn,
                        {"event_id": event_id, "event_hash": event_hash, "committed": True},
                        purpose="research.outbox-event-commit.v1",
                        created_at=str(document["occurred_at"]),
                    )
                )
        return {"records": tuple(record_receipts), "events": tuple(event_receipts)}

    def _verify_runtime_dispatch_domain_authority(
        self,
        *,
        workspace_id: str,
        project_id: str,
        operations: Sequence[Mapping[str, Any]],
        events: Sequence[Mapping[str, Any]],
        authority: Mapping[str, Any] | None,
    ) -> bool:
        """Permit one late output commit only from an exact signed dispatch."""

        if (
            not isinstance(authority, Mapping)
            or set(authority) != {
                "runtime_request_id", "runtime_receipt_hash",
                "authorization_receipt_hash",
            }
            or len(operations) != 1
            or len(events) != 1
        ):
            return False
        operation = dict(operations[0])
        value = operation.get("value")
        event = events[0]
        runtime_request_id = str(authority.get("runtime_request_id") or "")
        if (
            operation.get("kind") != "runtime_output"
            or not isinstance(value, Mapping)
            or value.get("runtime_request_id") != runtime_request_id
            or value.get("workspace_id") != workspace_id
            or value.get("project_id") != project_id
            or event.get("event_type") != "research.runtime.output.committed"
            or event.get("runtime_request_id") != runtime_request_id
            or event.get("workspace_id") != workspace_id
            or event.get("project_id") != project_id
        ):
            return False
        snapshot = self.conn.execute(
            """SELECT *
               FROM template_core_research_runtime_dispatch_authorizations_v1
               WHERE runtime_request_id=?""",
            (runtime_request_id,),
        ).fetchone()
        if snapshot is None:
            return False
        payload = self._runtime_dispatch_authorization_payload(snapshot)
        self._verify_runtime_dispatch_authorization_row(snapshot, payload)
        if not (
            snapshot["authorization_receipt_hash"]
            == authority.get("authorization_receipt_hash")
            and snapshot["workspace_id"] == workspace_id
            and snapshot["project_id"] == project_id
            and snapshot["task_id"] == value.get("task_id")
            and snapshot["plan_id"] == value.get("plan_id")
            and snapshot["run_id"] == value.get("run_id")
            and snapshot["agent_id"] == value.get("agent_id")
        ):
            return False
        try:
            loaded = self._load_runtime_output_locked(
                runtime_request_id=runtime_request_id,
                output_ref=str(value.get("output_ref") or ""),
                expected_workspace_id=workspace_id,
                expected_project_id=project_id,
                expected_run_id=str(value.get("run_id") or ""),
                expected_artifact_id=str(value.get("artifact_id") or ""),
                expected_role=str(value.get("role") or ""),
                expected_runtime_receipt_hash=str(
                    authority.get("runtime_receipt_hash") or ""
                ),
            )
            committed_at = str(loaded["runtime_receipt_created_at"])
            idempotency_key = _runtime_output_idempotency_key(
                runtime_request_id, loaded["runtime_receipt_hash"],
            )
            if value.get("idempotency_key") != idempotency_key:
                return False
            expected_event_hash = canonical_hash({
                'runtime_request_id': runtime_request_id,
                'runtime_receipt_hash': loaded['runtime_receipt_hash'],
            })
            expected_event_id = f"evt_research_runtime_output_{expected_event_hash}"
            expected_operation = {
                "kind": "runtime_output",
                "record_id": loaded["artifact_id"],
                "expected_version": 0,
                "value": self._runtime_output_domain_value(
                    loaded=loaded, idempotency_key=idempotency_key,
                    committed_at=committed_at,
                ),
            }
            expected_event = self._runtime_output_event(
                loaded=loaded, event_id=expected_event_id,
                committed_at=committed_at,
            )
        except (KeyError, TypeError, ValueError, ResearchError):
            return False
        return operation == expected_operation and dict(event) == expected_event

    @contextmanager
    def _atomic(self, name: str):
        self.conn.execute(f"SAVEPOINT {name}")
        try:
            yield
            self.conn.execute(f"RELEASE SAVEPOINT {name}")
        except Exception:
            self.conn.execute(f"ROLLBACK TO SAVEPOINT {name}")
            self.conn.execute(f"RELEASE SAVEPOINT {name}")
            raise


class GovernedResearchOperationsCore:
    """Execute registered Core use cases once; unregistered paths fail closed."""

    def __init__(
        self,
        conn: sqlite3.Connection,
        *,
        issuer: CoreReceiptIssuer,
        write_handlers: Mapping[str, "GovernedResearchUseCase"],
        read_handlers: Mapping[
            str, Callable[[str, CoreRefs], Mapping[str, Any]]
        ],
        receipt_verifier: CoreReceiptVerifier | None = None,
        owner_lease_seconds: int = 120,
        base_authorizer: Callable[
            [int, str | None, str | None, str | None, str | None], int
        ] | None = None,
    ) -> None:
        self.conn = conn
        self.issuer = issuer
        self.receipt_verifier = receipt_verifier or getattr(
            issuer, "receipt_verifier", None,
        )
        self.write_handlers = dict(write_handlers)
        self.read_handlers = dict(read_handlers)
        if isinstance(owner_lease_seconds, bool) or not 30 <= owner_lease_seconds <= 300:
            raise ValueError("Research operation owner lease must be between 30 and 300 seconds")
        self.owner_lease_seconds = owner_lease_seconds
        self._base_authorizer = base_authorizer
        self._deny_handler_transaction_control = False
        self.conn.set_authorizer(self._connection_authorizer)
        if any(
            not isinstance(handler, GovernedResearchUseCase)
            for handler in self.write_handlers.values()
        ):
            raise TypeError("Research write handlers must implement execute-once reconciliation")
        modes = {
            str(getattr(handler, "transaction_mode", "external"))
            for handler in self.write_handlers.values()
        }
        if not modes.issubset({"external", "sqlite"}):
            raise ValueError("Research use-case transaction mode is invalid")
        if any(
            isinstance(handler.timeout_seconds, bool)
            or not 1 <= handler.timeout_seconds <= 60
            or handler.timeout_seconds + 30 > owner_lease_seconds
            for handler in self.write_handlers.values()
        ):
            raise ValueError("Research use-case timeout must fit safely inside the owner lease")

    def query_research(self, *, resource: str, refs: CoreRefs) -> Mapping[str, Any]:
        handler = self.read_handlers.get(resource)
        if handler is None and re.fullmatch(
            r"attempts/[A-Za-z0-9][A-Za-z0-9_.:-]{0,127}/logs", resource,
        ):
            handler = self.read_handlers.get("attempts/logs")
        if handler is None:
            raise RuntimeError("Research read operation is not mounted")
        result = dict(handler(resource, refs))
        return {
            **result,
            "resource": resource,
            "workspace_id": refs.workspace_id,
            "project_id": refs.project_id,
        }

    def _connection_authorizer(
        self,
        action: int,
        _arg1: str | None,
        _arg2: str | None,
        _database: str | None,
        _source: str | None,
    ) -> int:
        if self._base_authorizer is not None:
            baseline = self._base_authorizer(
                action, _arg1, _arg2, _database, _source,
            )
            if baseline != sqlite3.SQLITE_OK:
                return baseline
        if self._deny_handler_transaction_control and action in {
            sqlite3.SQLITE_TRANSACTION,
            sqlite3.SQLITE_ATTACH,
            sqlite3.SQLITE_DETACH,
            sqlite3.SQLITE_PRAGMA,
        }:
            return sqlite3.SQLITE_DENY
        return sqlite3.SQLITE_OK

    @contextmanager
    def _handler_transaction_wall(self):
        if self._deny_handler_transaction_control:
            raise RuntimeError("Research handler transaction wall is already active")
        self._deny_handler_transaction_control = True
        try:
            yield
        finally:
            self._deny_handler_transaction_control = False

    def execute_research_once(
        self,
        *,
        operation: str,
        request: Mapping[str, Any],
        refs: CoreRefs,
        request_hash: str,
    ) -> Mapping[str, Any]:
        if request_hash != canonical_hash(request):
            raise ValueError("Research operation request hash mismatch")
        expected_scope = {
            "operation": operation,
            "workspace_id": refs.workspace_id,
            "project_id": refs.project_id,
            "task_id": refs.task_id,
            "plan_id": refs.plan_id,
            "run_id": refs.run_id,
            "actor_id": refs.actor_id,
        }
        if any(request.get(key) != value for key, value in expected_scope.items()):
            raise ValueError("Research operation request scope does not match Core references")
        handler = self.write_handlers.get(operation)
        if handler is None:
            raise RuntimeError("Research write operation is not mounted")
        idempotency_key = str(dict(request.get("body") or {}).get("idempotency_key") or "")
        if not idempotency_key:
            raise ValueError("Research operation idempotency key is required")
        transaction_mode = str(getattr(handler, "transaction_mode", "external"))
        if transaction_mode == "sqlite":
            return self._execute_sqlite_atomic(
                operation=operation,
                request=request,
                refs=refs,
                request_hash=request_hash,
                idempotency_key=idempotency_key,
                handler=handler,
            )
        if self.conn.in_transaction:
            raise RuntimeError(
                "External Research operation cannot join a caller-owned SQLite transaction"
            )
        owner_token = f"research-owner-{secrets.token_hex(16)}"
        existing = self.conn.execute(
            """SELECT * FROM template_research_operations_v1
               WHERE workspace_id=? AND operation=? AND idempotency_key=?""",
            (refs.workspace_id, operation, idempotency_key),
        ).fetchone()
        if existing is not None:
            if existing["request_hash"] != request_hash:
                raise ResearchError(
                    "research.operation_idempotency_conflict",
                    "Research operation idempotency conflict",
                )
            if existing["status"] == "committed" and existing["receipt_json"]:
                return self._read_committed_operation(
                    existing, operation=operation, request=request, refs=refs,
                    request_hash=request_hash, idempotency_key=idempotency_key,
                    handler=handler,
                )
            else:
                if (
                    existing["status"] in {"executing", "reconciling"}
                    and _lease_is_live(existing["owner_lease_expires_at"])
                ):
                    raise RuntimeError("Research operation is already owned and in progress")
                # A non-committed replay can still reach a downstream
                # reconciliation side effect, so re-check current policy before
                # making the ownership claim durable.  Exact committed replays
                # above remain read-only and do not repeat preflight.
                self._run_preflight(
                    handler=handler,
                    request=request,
                    refs=refs,
                    request_hash=request_hash,
                )
                changed = self.conn.execute(
                    """UPDATE template_research_operations_v1
                       SET status='reconciling',owner_token=?,owner_lease_expires_at=?
                       WHERE request_hash=? AND status IN ('executing','uncertain','reconciling')
                         AND (status='uncertain' OR owner_lease_expires_at IS NULL
                              OR julianday(owner_lease_expires_at) IS NULL
                              OR julianday(owner_lease_expires_at)<=julianday(?))""",
                    (
                        owner_token,
                        self._owner_lease_deadline(),
                        request_hash,
                        _utc_now(),
                    ),
                ).rowcount
                self.conn.commit()
                if changed != 1:
                    raise RuntimeError("Research operation ownership changed before reconciliation")
                try:
                    staged = self._load_staged_external_result(existing)
                    if staged is not None and callable(
                        getattr(handler, "finalize_sqlite", None)
                    ):
                        result = self._validate_external_stage(
                            handler=handler,
                            request=request,
                            refs=refs,
                            request_hash=request_hash,
                            staged_result=staged,
                        )
                        if result != staged:
                            raise ResearchError(
                                "research.operation_staged_result_invalid",
                                "Research durable stage changed during semantic validation",
                            )
                    else:
                        result = dict(
                            handler.reconcile(
                                request=request,
                                refs=refs,
                                request_hash=request_hash,
                            )
                        )
                        if callable(getattr(handler, "finalize_sqlite", None)):
                            result = self._validate_external_stage(
                                handler=handler,
                                request=request,
                                refs=refs,
                                request_hash=request_hash,
                                staged_result=result,
                            )
                            self._persist_staged_external_result(
                                request_hash=request_hash,
                                expected_status="reconciling",
                                owner_token=owner_token,
                                staged_result=result,
                            )
                except Exception:
                    # The ownership claim above is already durable.  Roll back
                    # any unfinished handler transaction before releasing only
                    # our exact lease, so another request can reconcile without
                    # waiting for an artificial live-owner timeout.  The CAS
                    # deliberately preserves a downstream callback that already
                    # committed the operation or transferred ownership.
                    self.conn.rollback()
                    self.conn.execute(
                        """UPDATE template_research_operations_v1
                           SET status='uncertain',owner_token=NULL,
                               owner_lease_expires_at=NULL
                           WHERE request_hash=? AND status='reconciling'
                             AND owner_token=?""",
                        (request_hash, owner_token),
                    )
                    self.conn.commit()
                    raise
                return self._commit_operation_result(
                    operation=operation,
                    request=request,
                    refs=refs,
                    request_hash=request_hash,
                    idempotency_key=idempotency_key,
                    result=result,
                    expected_status="reconciling",
                    owner_token=owner_token,
                    handler=handler,
                )
        else:
            # Optional handler validation must precede the first durable intent.
            # It is deliberately duck-typed rather than part of the
            # runtime-checkable protocol so existing execute/reconcile handlers
            # remain compatible.
            self._run_preflight(
                handler=handler,
                request=request,
                refs=refs,
                request_hash=request_hash,
            )
            try:
                self.conn.execute(
                    """INSERT INTO template_research_operations_v1(
                           request_hash,workspace_id,project_id,run_id,operation,
                           idempotency_key,request_json,status,owner_token,
                           owner_lease_expires_at,result_json,prepared_at,committed_at
                       ) VALUES(?,?,?,?,?,?,?,'executing',?,?,NULL,?,NULL)""",
                    (
                        request_hash,
                        refs.workspace_id,
                        refs.project_id,
                        refs.run_id,
                        operation,
                        idempotency_key,
                        _json(request),
                        owner_token,
                        self._owner_lease_deadline(),
                        _request_timestamp(request),
                    ),
                )
            except sqlite3.IntegrityError:
                self.conn.rollback()
                conflict = self.conn.execute(
                    """SELECT request_hash FROM template_research_operations_v1
                       WHERE workspace_id=? AND operation=? AND idempotency_key=?""",
                    (refs.workspace_id, operation, idempotency_key),
                ).fetchone()
                if conflict is not None:
                    if conflict["request_hash"] != request_hash:
                        raise ResearchError(
                            "research.operation_idempotency_conflict",
                            "Research operation idempotency conflict",
                        )
                    return self.execute_research_once(
                        operation=operation,
                        request=request,
                        refs=refs,
                        request_hash=request_hash,
                    )
                conflict = self.conn.execute(
                    """SELECT workspace_id,operation,idempotency_key
                       FROM template_research_operations_v1 WHERE request_hash=?""",
                    (request_hash,),
                ).fetchone()
                if conflict is not None:
                    if tuple(conflict) != (
                        refs.workspace_id,
                        operation,
                        idempotency_key,
                    ):
                        raise ValueError("Research operation request hash authority conflict")
                    return self.execute_research_once(
                        operation=operation,
                        request=request,
                        refs=refs,
                        request_hash=request_hash,
                    )
                raise RuntimeError("Research operation conflict could not be resolved")
            self.conn.commit()
            try:
                result = dict(
                    handler.execute_once(
                        request=request,
                        refs=refs,
                        request_hash=request_hash,
                    )
                )
                if callable(getattr(handler, "finalize_sqlite", None)):
                    result = self._validate_external_stage(
                        handler=handler,
                        request=request,
                        refs=refs,
                        request_hash=request_hash,
                        staged_result=result,
                    )
                    self._persist_staged_external_result(
                        request_hash=request_hash,
                        expected_status="executing",
                        owner_token=owner_token,
                        staged_result=result,
                    )
            except Exception:
                self.conn.execute(
                    """UPDATE template_research_operations_v1
                       SET status='uncertain',owner_token=NULL,owner_lease_expires_at=NULL
                       WHERE request_hash=? AND status='executing' AND owner_token=?""",
                    (request_hash, owner_token),
                )
                self.conn.commit()
                raise
            return self._commit_operation_result(
                operation=operation,
                request=request,
                refs=refs,
                request_hash=request_hash,
                idempotency_key=idempotency_key,
                result=result,
                expected_status="executing",
                owner_token=owner_token,
                handler=handler,
            )

    def _execute_sqlite_atomic(
        self,
        *,
        operation: str,
        request: Mapping[str, Any],
        refs: CoreRefs,
        request_hash: str,
        idempotency_key: str,
        handler: "GovernedResearchUseCase",
    ) -> Mapping[str, Any]:
        owner_token = f"research-owner-{secrets.token_hex(16)}"
        with _transaction_scope(self.conn, "research_sqlite_operation", immediate=True):
            existing = self.conn.execute(
                """SELECT * FROM template_research_operations_v1
                   WHERE workspace_id=? AND operation=? AND idempotency_key=?""",
                (refs.workspace_id, operation, idempotency_key),
            ).fetchone()
            if existing is not None:
                if existing["request_hash"] != request_hash:
                    raise ResearchError(
                        "research.operation_idempotency_conflict",
                        "Research operation idempotency conflict",
                    )
                if existing["status"] == "committed" and existing["receipt_json"]:
                    return self._read_committed_operation(
                        existing, operation=operation, request=request, refs=refs,
                        request_hash=request_hash, idempotency_key=idempotency_key,
                        handler=handler,
                    )
                if (
                    existing["status"] in {"executing", "reconciling"}
                    and _lease_is_live(existing["owner_lease_expires_at"])
                ):
                    raise RuntimeError("Research operation is already owned and in progress")
                self._run_preflight(
                    handler=handler,
                    request=request,
                    refs=refs,
                    request_hash=request_hash,
                )
                changed = self.conn.execute(
                    """UPDATE template_research_operations_v1
                       SET status='reconciling',owner_token=?,owner_lease_expires_at=?
                       WHERE request_hash=? AND status IN ('executing','uncertain','reconciling')
                         AND (status='uncertain' OR owner_lease_expires_at IS NULL
                              OR julianday(owner_lease_expires_at) IS NULL
                              OR julianday(owner_lease_expires_at)<=julianday(?))""",
                    (
                        owner_token,
                        self._owner_lease_deadline(),
                        request_hash,
                        _utc_now(),
                    ),
                ).rowcount
                if changed != 1:
                    raise RuntimeError(
                        "Research operation ownership changed before reconciliation"
                    )
                with self._handler_transaction_wall():
                    result = dict(
                        handler.reconcile(
                            request=request,
                            refs=refs,
                            request_hash=request_hash,
                        )
                    )
                return self._stage_operation_result(
                    operation=operation,
                    request=request,
                    refs=refs,
                    request_hash=request_hash,
                    idempotency_key=idempotency_key,
                    result=result,
                    expected_status="reconciling",
                    owner_token=owner_token,
                )

            hash_owner = self.conn.execute(
                """SELECT workspace_id,operation,idempotency_key
                   FROM template_research_operations_v1 WHERE request_hash=?""",
                (request_hash,),
            ).fetchone()
            if hash_owner is not None:
                if tuple(hash_owner) != (
                    refs.workspace_id,
                    operation,
                    idempotency_key,
                ):
                    raise ValueError("Research operation request hash authority conflict")
                raise RuntimeError("Research operation canonical intent is unavailable")
            self._run_preflight(
                handler=handler,
                request=request,
                refs=refs,
                request_hash=request_hash,
            )
            self.conn.execute(
                """INSERT INTO template_research_operations_v1(
                       request_hash,workspace_id,project_id,run_id,operation,
                       idempotency_key,request_json,status,owner_token,
                       owner_lease_expires_at,result_json,prepared_at,committed_at
                   ) VALUES(?,?,?,?,?,?,?,'executing',?,?,NULL,?,NULL)""",
                (
                    request_hash,
                    refs.workspace_id,
                    refs.project_id,
                    refs.run_id,
                    operation,
                    idempotency_key,
                    _json(request),
                    owner_token,
                    self._owner_lease_deadline(),
                    _request_timestamp(request),
                ),
            )
            with self._handler_transaction_wall():
                result = dict(
                    handler.execute_once(
                        request=request,
                        refs=refs,
                        request_hash=request_hash,
                    )
                )
            return self._stage_operation_result(
                operation=operation,
                request=request,
                refs=refs,
                request_hash=request_hash,
                idempotency_key=idempotency_key,
                result=result,
                expected_status="executing",
                owner_token=owner_token,
            )

    def _run_preflight(
        self,
        *,
        handler: "GovernedResearchUseCase",
        request: Mapping[str, Any],
        refs: CoreRefs,
        request_hash: str,
    ) -> None:
        preflight = getattr(handler, "preflight", None)
        if not callable(preflight):
            return

        # Give validation a detached request and references.  A faulty handler
        # therefore cannot mutate the caller's authoritative request/scope, and
        # any attempted mutation of its snapshots fails closed before an intent
        # row or downstream callback can be reached.
        checked_request = json.loads(_json(request))
        checked_refs = CoreRefs(
            refs.workspace_id,
            refs.project_id,
            refs.task_id,
            refs.plan_id,
            refs.run_id,
            refs.actor_id,
        )
        expected_scope = (
            refs.workspace_id,
            refs.project_id,
            refs.task_id,
            refs.plan_id,
            refs.run_id,
            refs.actor_id,
        )
        # The callback is a read-only validation hook.  A savepoint makes any
        # accidental SQLite writes through a captured connection ephemeral on
        # both success and failure.  External I/O cannot be rolled back here,
        # so handlers must keep preflight free of external side effects.
        savepoint = f"research_preflight_{secrets.token_hex(8)}"
        self.conn.execute(f"SAVEPOINT {savepoint}")
        try:
            with self._handler_transaction_wall():
                preflight(
                    request=checked_request,
                    refs=checked_refs,
                    request_hash=request_hash,
                )
        except Exception:
            try:
                self.conn.execute(f"ROLLBACK TO SAVEPOINT {savepoint}")
                self.conn.execute(f"RELEASE SAVEPOINT {savepoint}")
            except sqlite3.Error as cleanup_error:
                raise RuntimeError(
                    "Research operation preflight violated its SQLite transaction boundary"
                ) from cleanup_error
            raise
        try:
            self.conn.execute(f"ROLLBACK TO SAVEPOINT {savepoint}")
            self.conn.execute(f"RELEASE SAVEPOINT {savepoint}")
        except sqlite3.Error as cleanup_error:
            raise RuntimeError(
                "Research operation preflight violated its SQLite transaction boundary"
            ) from cleanup_error
        observed_scope = (
            checked_refs.workspace_id,
            checked_refs.project_id,
            checked_refs.task_id,
            checked_refs.plan_id,
            checked_refs.run_id,
            checked_refs.actor_id,
        )
        if observed_scope != expected_scope:
            raise ValueError("Research operation preflight mutated Core scope")
        if canonical_hash(checked_request) != request_hash:
            raise ValueError("Research operation preflight mutated the request")

    def _validate_external_stage(
        self,
        *,
        handler: "GovernedResearchUseCase",
        request: Mapping[str, Any],
        refs: CoreRefs,
        request_hash: str,
        staged_result: Mapping[str, Any],
    ) -> dict[str, Any]:
        validate = getattr(handler, "validate_staged_result", None)
        if not callable(validate):
            raise RuntimeError(
                "External Research SQLite finalizer requires staged-result validation"
            )
        checked_stage = json.loads(_json(dict(staged_result)))
        savepoint = f"research_external_stage_validate_{secrets.token_hex(8)}"
        self.conn.execute(f"SAVEPOINT {savepoint}")
        try:
            with self._handler_transaction_wall():
                validated = validate(
                    request=json.loads(_json(request)),
                    refs=CoreRefs(
                        refs.workspace_id, refs.project_id, refs.task_id,
                        refs.plan_id, refs.run_id, refs.actor_id,
                    ),
                    request_hash=request_hash,
                    staged_result=checked_stage,
                )
        except Exception:
            try:
                self.conn.execute(f"ROLLBACK TO SAVEPOINT {savepoint}")
                self.conn.execute(f"RELEASE SAVEPOINT {savepoint}")
            except sqlite3.Error as cleanup_error:
                raise RuntimeError(
                    "Research staged-result validation violated its SQLite boundary"
                ) from cleanup_error
            raise
        try:
            self.conn.execute(f"ROLLBACK TO SAVEPOINT {savepoint}")
            self.conn.execute(f"RELEASE SAVEPOINT {savepoint}")
        except sqlite3.Error as cleanup_error:
            raise RuntimeError(
                "Research staged-result validation violated its SQLite boundary"
            ) from cleanup_error
        if not isinstance(validated, Mapping):
            raise TypeError("Research staged-result validator must return an object")
        try:
            canonical = _json(dict(validated))
        except (TypeError, ValueError, RecursionError) as exc:
            raise ValueError("Research staged result is not canonical JSON") from exc
        if not 2 <= len(canonical.encode("utf-8")) <= 1_048_576:
            raise ValueError("Research staged result exceeds the durable safety bound")
        return json.loads(canonical)

    def _persist_staged_external_result(
        self,
        *,
        request_hash: str,
        expected_status: str,
        owner_token: str,
        staged_result: Mapping[str, Any],
    ) -> None:
        canonical = _json(dict(staged_result))
        staged_hash = canonical_hash(dict(staged_result))
        with _transaction_scope(
            self.conn, "research_external_stage_persist", immediate=True,
        ):
            changed = self.conn.execute(
                """UPDATE template_research_operations_v1
                   SET staged_result_json=?,staged_result_hash=?
                   WHERE request_hash=? AND status=? AND owner_token=?
                     AND (
                       (staged_result_json IS NULL AND staged_result_hash IS NULL)
                       OR (staged_result_json=? AND staged_result_hash=?)
                     )""",
                (
                    canonical, staged_hash, request_hash, expected_status,
                    owner_token, canonical, staged_hash,
                ),
            ).rowcount
            if changed != 1:
                raise ResearchError(
                    "research.operation_staged_result_conflict",
                    "Research staged result changed before durable persistence",
                )
            row = self.conn.execute(
                """SELECT staged_result_json,staged_result_hash
                   FROM template_research_operations_v1 WHERE request_hash=?""",
                (request_hash,),
            ).fetchone()
            if row is None or tuple(row) != (canonical, staged_hash):
                raise ResearchError(
                    "research.operation_staged_result_invalid",
                    "Research staged result failed exact durable readback",
                )

    @staticmethod
    def _load_staged_external_result(row: sqlite3.Row) -> dict[str, Any] | None:
        raw = row["staged_result_json"]
        raw_hash = row["staged_result_hash"]
        if raw is None and raw_hash is None:
            return None
        if raw is None or raw_hash is None:
            raise ResearchError(
                "research.operation_staged_result_invalid",
                "Research staged result has a partial durable binding",
            )
        try:
            decoded = json.loads(raw)
        except (TypeError, ValueError, json.JSONDecodeError) as exc:
            raise ResearchError(
                "research.operation_staged_result_invalid",
                "Research staged result is not valid JSON",
            ) from exc
        if (
            not isinstance(decoded, Mapping)
            or _json(dict(decoded)) != raw
            or canonical_hash(decoded) != raw_hash
        ):
            raise ResearchError(
                "research.operation_staged_result_invalid",
                "Research staged result failed canonical hash readback",
            )
        return dict(decoded)

    def _commit_operation_result(
        self,
        *,
        operation: str,
        request: Mapping[str, Any],
        refs: CoreRefs,
        request_hash: str,
        idempotency_key: str,
        result: Mapping[str, Any],
        expected_status: str,
        owner_token: str,
        handler: "GovernedResearchUseCase | None" = None,
    ) -> dict[str, Any]:
        if self.conn.in_transaction:
            self.conn.rollback()
            self._release_external_owner(
                request_hash=request_hash,
                expected_status=expected_status,
                owner_token=owner_token,
            )
            raise RuntimeError(
                "External Research use case returned with an open SQLite transaction"
            )
        try:
            with _transaction_scope(
                self.conn, "research_operation_result_commit", immediate=True,
            ):
                finalizer = (
                    None if handler is None else getattr(handler, "finalize_sqlite", None)
                )
                final_result = dict(result)
                if callable(finalizer):
                    durable = self.conn.execute(
                        """SELECT * FROM template_research_operations_v1
                           WHERE request_hash=?""",
                        (request_hash,),
                    ).fetchone()
                    if durable is None:
                        raise ResearchError(
                            "research.operation_staged_result_invalid",
                            "Research staged operation intent is missing",
                        )
                    exact_stage = self._load_staged_external_result(durable)
                    if exact_stage is None or exact_stage != final_result:
                        raise ResearchError(
                            "research.operation_staged_result_conflict",
                            "Research finalizer input changed from the durable stage",
                        )
                    with self._handler_transaction_wall():
                        finalized = finalizer(
                            request=json.loads(_json(request)),
                            refs=CoreRefs(
                                refs.workspace_id, refs.project_id, refs.task_id,
                                refs.plan_id, refs.run_id, refs.actor_id,
                            ),
                            request_hash=request_hash,
                            staged_result=json.loads(_json(exact_stage)),
                        )
                    if not self.conn.in_transaction:
                        raise RuntimeError(
                            "Research SQLite finalizer escaped the Core transaction"
                        )
                    if not isinstance(finalized, Mapping):
                        raise TypeError("Research SQLite finalizer must return an object")
                    final_result = dict(finalized)
                return self._stage_operation_result(
                    operation=operation,
                    request=request,
                    refs=refs,
                    request_hash=request_hash,
                    idempotency_key=idempotency_key,
                    result=final_result,
                    expected_status=expected_status,
                    owner_token=owner_token,
                )
        except Exception:
            self._release_external_owner(
                request_hash=request_hash,
                expected_status=expected_status,
                owner_token=owner_token,
            )
            raise

    def _stage_operation_result(
        self,
        *,
        operation: str,
        request: Mapping[str, Any],
        refs: CoreRefs,
        request_hash: str,
        idempotency_key: str,
        result: Mapping[str, Any],
        expected_status: str,
        owner_token: str,
    ) -> dict[str, Any]:
        if not self.conn.in_transaction:
            raise RuntimeError("Research operation result requires an active transaction")
        committed_at = str(result.get("committed_at") or "")
        if not committed_at:
            raise ValueError("Research Core use case must return committed_at")
        payload = {
            **dict(result),
            "operation": operation,
            "request_hash": request_hash,
            "run_id": refs.run_id,
            "committed": True,
        }
        envelope = self.issuer.issue_audited(
            self.conn,
            payload,
            purpose="research.operation-execute.v1",
            created_at=committed_at,
        )
        changed = self.conn.execute(
            """UPDATE template_research_operations_v1
               SET status='committed',result_json=?,receipt_json=?,committed_at=?,
                   owner_token=NULL,owner_lease_expires_at=NULL
               WHERE request_hash=? AND status=? AND owner_token=? AND workspace_id=?
                 AND project_id=? AND run_id=? AND operation=? AND idempotency_key=?
                 AND request_json=?""",
            (
                _json(payload),
                _json(envelope),
                committed_at,
                request_hash,
                expected_status,
                owner_token,
                refs.workspace_id,
                refs.project_id,
                refs.run_id,
                operation,
                idempotency_key,
                _json(request),
            ),
        ).rowcount
        if changed != 1:
            raise ValueError("Research operation durable intent changed before commit")
        return envelope

    def _read_committed_operation(
        self,
        row: sqlite3.Row,
        *,
        operation: str,
        request: Mapping[str, Any],
        refs: CoreRefs,
        request_hash: str,
        idempotency_key: str,
        handler: "GovernedResearchUseCase",
    ) -> dict[str, Any]:
        """Fail closed unless a committed replay exactly matches signed Core state."""

        if self.receipt_verifier is None:
            raise ResearchError(
                "research.operation_receipt_verifier_missing",
                "committed Research operation replay requires a Core receipt verifier",
            )
        expected_row = {
            "request_hash": request_hash,
            "workspace_id": refs.workspace_id,
            "project_id": refs.project_id,
            "run_id": refs.run_id,
            "operation": operation,
            "idempotency_key": idempotency_key,
            "request_json": _json(request),
            "status": "committed",
        }
        if any(row[key] != value for key, value in expected_row.items()):
            raise ResearchError(
                "research.operation_replay_integrity_invalid",
                "committed Research operation scope or request binding changed",
            )
        try:
            receipt = json.loads(row["receipt_json"])
            stored_result = json.loads(row["result_json"])
        except (TypeError, ValueError, json.JSONDecodeError) as exc:
            raise ResearchError(
                "research.operation_replay_integrity_invalid",
                "committed Research operation is not canonical JSON",
            ) from exc
        if (
            not isinstance(receipt, Mapping)
            or not isinstance(stored_result, Mapping)
            or _json(receipt) != row["receipt_json"]
            or _json(stored_result) != row["result_json"]
        ):
            raise ResearchError(
                "research.operation_replay_integrity_invalid",
                "committed Research operation canonical readback changed",
            )
        verified = require_core_receipt(
            receipt,
            trust=self.receipt_verifier,
            purpose="research.operation-execute/v1",
            bindings={
                "operation": operation,
                "request_hash": request_hash,
                "run_id": refs.run_id,
                "committed": True,
            },
        )
        signed_payload = dict(receipt["payload"])
        proof = dict(receipt["proof"])
        key_id = str(proof.get("key_id") or "")
        key_fingerprint = str(proof.get("key_fingerprint_sha256") or "")
        expected_signed = {
            "authority": "mis_core",
            (
                "core_audit_id" if "audit_id" in stored_result else "audit_id"
            ): signed_payload.get(
                "core_audit_id" if "audit_id" in stored_result else "audit_id"
            ),
            "issuer_key_id": key_id,
            "issuer_key_fingerprint": key_fingerprint,
            **dict(stored_result),
        }
        committed_at = str(row["committed_at"] or "")
        if (
            signed_payload != expected_signed
            or verified.get("committed_at") != committed_at
            or stored_result.get("committed_at") != committed_at
        ):
            raise ResearchError(
                "research.operation_replay_integrity_invalid",
                "committed Research operation result or timestamp binding changed",
            )
        audit_id = str(
            signed_payload.get("core_audit_id")
            or signed_payload.get("audit_id")
            or ""
        )
        audit = self.conn.execute(
            """SELECT purpose,payload_hash,key_id,created_at
               FROM template_core_receipt_audit_v1 WHERE audit_id=?""",
            (audit_id,),
        ).fetchone()
        if audit is None or tuple(audit) != (
            "research.operation-execute.v1",
            canonical_hash(signed_payload),
            key_id,
            committed_at,
        ):
            raise ResearchError(
                "research.operation_replay_integrity_invalid",
                "committed Research operation Audit binding changed",
            )
        try:
            _verify_canonical_audit_anchor(
                signed_payload,
                purpose="research.operation-execute.v1",
                key_id=key_id,
                key_fingerprint=key_fingerprint,
                core_connection=self.conn,
            )
        except ValueError as exc:
            raise ResearchError(
                "research.operation_replay_integrity_invalid",
                "committed Research operation Audit chain changed",
            ) from exc
        verify_readback = getattr(handler, "verify_committed_replay", None)
        if callable(verify_readback):
            stage = self._load_staged_external_result(row)
            if stage is None and str(
                getattr(handler, "transaction_mode", "external")
            ) != "sqlite":
                raise ResearchError(
                    "research.operation_replay_integrity_invalid",
                    "committed Research operation lost its durable safe stage",
                )
            savepoint = f"research_operation_replay_verify_{secrets.token_hex(8)}"
            self.conn.execute(f"SAVEPOINT {savepoint}")
            try:
                with self._handler_transaction_wall():
                    checked = verify_readback(
                        request=json.loads(_json(request)),
                        refs=CoreRefs(
                            refs.workspace_id, refs.project_id, refs.task_id,
                            refs.plan_id, refs.run_id, refs.actor_id,
                        ),
                        request_hash=request_hash,
                        staged_result=(
                            {} if stage is None else json.loads(_json(stage))
                        ),
                        committed_result=json.loads(_json(stored_result)),
                    )
            except Exception:
                self.conn.execute(f"ROLLBACK TO SAVEPOINT {savepoint}")
                self.conn.execute(f"RELEASE SAVEPOINT {savepoint}")
                raise
            self.conn.execute(f"ROLLBACK TO SAVEPOINT {savepoint}")
            self.conn.execute(f"RELEASE SAVEPOINT {savepoint}")
            if checked is not True:
                raise ResearchError(
                    "research.operation_replay_integrity_invalid",
                    "committed Research operation domain readback was not verified",
                )
        return dict(receipt)

    def _release_external_owner(
        self, *, request_hash: str, expected_status: str, owner_token: str,
    ) -> None:
        with _transaction_scope(
            self.conn, "research_operation_owner_release", immediate=True,
        ):
            self.conn.execute(
                """UPDATE template_research_operations_v1
                   SET status='uncertain',owner_token=NULL,owner_lease_expires_at=NULL
                   WHERE request_hash=? AND status=? AND owner_token=?""",
                (request_hash, expected_status, owner_token),
            )

    def _owner_lease_deadline(self) -> str:
        return (
            datetime.now(timezone.utc) + timedelta(seconds=self.owner_lease_seconds)
        ).isoformat().replace("+00:00", "Z")


@runtime_checkable
class GovernedResearchUseCase(Protocol):
    """Protocol-like base for side-effect-safe Core use cases.

    ``execute_once`` receives an already durable request hash.  ``reconcile``
    must query that same downstream idempotency identity and may never blindly
    repeat an external side effect.  A handler may also expose a duck-typed
    ``preflight`` method for read-only validation, but it must perform no
    external side effects and is intentionally not part of this protocol.
    """

    timeout_seconds: int

    def execute_once(
        self, *, request: Mapping[str, Any], refs: CoreRefs, request_hash: str
    ) -> Mapping[str, Any]: ...

    def reconcile(
        self, *, request: Mapping[str, Any], refs: CoreRefs, request_hash: str
    ) -> Mapping[str, Any]: ...


def _json(value: Mapping[str, Any]) -> str:
    return json.dumps(
        value,
        ensure_ascii=False,
        sort_keys=True,
        separators=(",", ":"),
        allow_nan=False,
    )


def _canonical_json_object(value: Any) -> dict[str, Any]:
    try:
        decoded = json.loads(json.dumps(
            value,
            ensure_ascii=False,
            sort_keys=True,
            separators=(",", ":"),
            allow_nan=False,
        ))
    except (TypeError, ValueError, json.JSONDecodeError) as exc:
        raise ValueError("runtime readback document is not canonical JSON") from exc
    if not isinstance(decoded, dict):
        raise ValueError("runtime readback document must be an object")
    return decoded


def _runtime_request_document(request: Any) -> dict[str, Any]:
    names = (
        "runtime_request_id", "workspace_id", "project_id", "template_id",
        "profile_id", "run_id", "agent_id", "team_id", "provider", "model",
        "policy_hash", "idempotency_key", "checkpoint_ref", "input_ref",
        "expected_output_schema", "expected_output_schema_version",
    )
    try:
        document = {name: getattr(request, name) for name in names}
    except AttributeError as exc:
        raise ValueError("runtime request document is incomplete") from exc
    return _canonical_json_object(document)


def _runtime_request_document_from_row(row: sqlite3.Row) -> dict[str, Any]:
    return _canonical_json_object({
        "runtime_request_id": row["runtime_request_id"],
        "workspace_id": row["workspace_id"],
        "project_id": row["project_id"],
        "template_id": row["template_id"],
        "profile_id": row["profile_id"],
        "run_id": row["run_id"],
        "agent_id": row["agent_id"],
        "team_id": row["team_id"],
        "provider": row["provider"],
        "model": row["model"],
        "policy_hash": row["policy_hash"],
        "idempotency_key": row["idempotency_key"],
        "checkpoint_ref": row["initial_checkpoint_ref"],
        "input_ref": row["input_ref"],
        "expected_output_schema": json.loads(row["expected_output_schema_json"]),
        "expected_output_schema_version": row["expected_output_schema_version"],
    })


def _runtime_request_hash_from_row(row: sqlite3.Row) -> str:
    contract = str(row["hash_contract_version"])
    document = _runtime_request_document_from_row(row)
    if contract != "runtime-request/v2":
        raise ValueError("runtime request hash contract is unsupported")
    return canonical_hash(document)


def _runtime_receipt_document_from_row(row: sqlite3.Row) -> dict[str, Any]:
    return _canonical_json_object({
        "runtime_receipt_id": row["runtime_receipt_id"],
        "runtime_request_id": row["runtime_request_id"],
        "request_hash": row["request_hash"],
        "revision": int(row["revision"]),
        "previous_receipt_hash": row["previous_receipt_hash"],
        "state": row["state"],
        "provider": row["provider"],
        "model": row["model"],
        "upstream_version": row["upstream_version"],
        "output_schema_version": row["output_schema_version"],
        "output_ref": row["output_ref"],
        "checkpoint_ref": row["checkpoint_ref"],
        "event_ids": json.loads(row["event_ids_json"]),
        "tool_call_ids": json.loads(row["tool_call_ids_json"]),
        "approval_ids": json.loads(row["approval_ids_json"]),
        "input_tokens": row["input_tokens"],
        "output_tokens": row["output_tokens"],
        "reasoning_tokens": row["reasoning_tokens"],
        "cost_usd": row["cost_usd"],
        "latency_ms": row["latency_ms"],
        "receipt_hash": row["receipt_hash"],
        "created_at": row["created_at"],
        "error_code": row["error_code"],
        "expected_output_schema": json.loads(row["expected_output_schema_json"]),
    })


def _runtime_receipt_hash_from_row(
    row: sqlite3.Row, document: Mapping[str, Any],
) -> str:
    contract = str(row["hash_contract_version"])
    payload = dict(document)
    payload.pop("receipt_hash", None)
    if contract != "runtime-receipt/v2":
        raise ValueError("runtime receipt hash contract is unsupported")
    return canonical_hash(payload)


@contextmanager
def _transaction_scope(
    conn: sqlite3.Connection, name: str, *, immediate: bool,
):
    """Own a top-level transaction or nest without committing the caller."""

    savepoint = f"{name}_{secrets.token_hex(8)}"
    owns_transaction = not conn.in_transaction
    if owns_transaction:
        conn.execute("BEGIN IMMEDIATE" if immediate else "BEGIN")
    else:
        conn.execute(f"SAVEPOINT {savepoint}")
    try:
        yield
        if owns_transaction:
            conn.commit()
        else:
            conn.execute(f"RELEASE SAVEPOINT {savepoint}")
    except Exception:
        if owns_transaction:
            conn.rollback()
        else:
            try:
                conn.execute(f"ROLLBACK TO SAVEPOINT {savepoint}")
                conn.execute(f"RELEASE SAVEPOINT {savepoint}")
            except sqlite3.Error as cleanup_error:
                raise RuntimeError(
                    "Research transaction scope was violated by its handler"
                ) from cleanup_error
        raise


def _parse_aware_future_time(value: str, *, field: str) -> datetime:
    try:
        parsed = datetime.fromisoformat(str(value).replace("Z", "+00:00"))
    except ValueError as exc:
        raise ResearchError(
            "research.local_execution_time_invalid", f"{field} is invalid",
        ) from exc
    if (
        parsed.tzinfo is None or parsed.utcoffset() is None
        or parsed <= datetime.now(timezone.utc)
    ):
        raise ResearchError(
            "research.local_execution_time_invalid",
            f"{field} must be a future timezone-aware timestamp",
        )
    return parsed


def _parse_aware_time(value: str, *, field: str) -> datetime:
    try:
        parsed = datetime.fromisoformat(str(value).replace("Z", "+00:00"))
    except ValueError as exc:
        raise ResearchError(
            "research.local_execution_time_invalid", f"{field} is invalid",
        ) from exc
    if parsed.tzinfo is None or parsed.utcoffset() is None:
        raise ResearchError(
            "research.local_execution_time_invalid",
            f"{field} must be a timezone-aware timestamp",
        )
    return parsed


def _verified_stored_record(row: sqlite3.Row) -> dict[str, Any]:
    value = json.loads(row["value_json"])
    if canonical_hash(value) != row["value_hash"]:
        raise ValueError("Research domain record failed its stored hash readback")
    return {**value, "version": int(row["version"])}


def _validate_literature_metadata_items(
    items: Sequence[Mapping[str, Any]],
) -> tuple[dict[str, Any], ...]:
    if (
        isinstance(items, (str, bytes, bytearray))
        or not isinstance(items, Sequence)
        or len(items) > _RESEARCH_LITERATURE_RESULT_LIMIT
    ):
        raise ResearchError(
            "research.literature_metadata_invalid",
            "safe literature metadata cardinality is invalid",
        )
    expected_keys = {
        "doi", "title", "authors", "year", "publication_url", "locator",
        "literature_id", "metadata_hash",
    }
    validated: list[dict[str, Any]] = []
    for raw in items:
        if not isinstance(raw, Mapping) or set(raw) != expected_keys:
            raise ResearchError(
                "research.literature_metadata_invalid",
                "safe literature metadata schema is invalid",
            )
        doi = raw.get("doi")
        title = raw.get("title")
        authors = raw.get("authors")
        year = raw.get("year")
        publication_url = raw.get("publication_url")
        if (
            not isinstance(doi, str)
            or _RESEARCH_CANONICAL_DOI.fullmatch(doi) is None
            or doi != doi.lower()
            or not isinstance(title, str)
            or not 1 <= len(title) <= 512
            or title != unicodedata.normalize("NFC", " ".join(title.split()))
            or any(unicodedata.category(character) in {"Cc", "Cs"} for character in title)
            or "<" in title
            or ">" in title
            or html.unescape(title) != title
            or not isinstance(authors, list)
            or not 1 <= len(authors) <= 32
            or isinstance(year, bool)
            or not isinstance(year, int)
            or not 1000 <= year <= 2200
            or publication_url != f"https://doi.org/{doi}"
            or raw.get("locator") != "Crossref metadata record"
        ):
            raise ResearchError(
                "research.literature_metadata_invalid",
                "safe literature metadata fields are invalid",
            )
        safe_authors: list[str] = []
        for author in authors:
            if (
                not isinstance(author, str)
                or not 1 <= len(author) <= 193
                or author != unicodedata.normalize("NFC", " ".join(author.split()))
                or any(
                    unicodedata.category(character) in {"Cc", "Cs"}
                    for character in author
                )
                or "<" in author
                or ">" in author
                or html.unescape(author) != author
            ):
                raise ResearchError(
                    "research.literature_metadata_invalid",
                    "safe literature author metadata is invalid",
                )
            reject_sensitive_text(author, path="research_literature.author")
            safe_authors.append(author)
        reject_sensitive_text(doi, path="research_literature.doi")
        reject_sensitive_text(title, path="research_literature.title")
        reject_sensitive_text(
            str(publication_url), path="research_literature.publication_url",
        )
        metadata = {
            "doi": doi,
            "title": title,
            "authors": safe_authors,
            "year": year,
            "publication_url": publication_url,
            "locator": "Crossref metadata record",
        }
        if (
            raw.get("literature_id")
            != f"lit_{canonical_hash({'identity': doi})[:20]}"
            or raw.get("metadata_hash") != canonical_hash(metadata)
        ):
            raise ResearchError(
                "research.literature_metadata_invalid",
                "safe literature identity or metadata hash is invalid",
            )
        validated.append(
            {
                **metadata,
                "literature_id": str(raw["literature_id"]),
                "metadata_hash": str(raw["metadata_hash"]),
            }
        )
    dois = [item["doi"] for item in validated]
    metadata_hashes = [item["metadata_hash"] for item in validated]
    if (
        dois != sorted(set(dois))
        or len(metadata_hashes) != len(set(metadata_hashes))
    ):
        raise ResearchError(
            "research.literature_metadata_invalid",
            "safe literature metadata identities are not deterministic",
        )
    return tuple(validated)


def _literature_artifact_id(
    *, refs: CoreRefs, request_hash: str, metadata_hash: str,
) -> str:
    identity = canonical_hash(
        {
            "schema": "research.literature-artifact-identity/v1",
            "workspace_id": refs.workspace_id,
            "project_id": refs.project_id,
            "request_hash": request_hash,
            "metadata_hash": metadata_hash,
        }
    )
    return f"art_literature_{identity[:32]}"


def _literature_base_artifact(
    *,
    refs: CoreRefs,
    artifact_id: str,
    item: Mapping[str, Any],
    committed_at: str,
) -> dict[str, Any]:
    return {
        "artifact_id": artifact_id,
        "task_id": refs.task_id,
        "run_id": refs.run_id,
        "artifact_type": "research_artifact",
        "title": _bounded_artifact_title(str(item["title"])),
        "uri": str(item["publication_url"]),
        "summary": f"Governed Crossref metadata record for DOI {item['doi']}.",
        "content_hash": str(item["metadata_hash"]),
        "created_at": committed_at,
    }


def _literature_artifact_authority(
    *, refs: CoreRefs, artifact_id: str, item: Mapping[str, Any],
) -> dict[str, Any]:
    return {
        "workspace_id": refs.workspace_id,
        "project_id": refs.project_id,
        "task_id": refs.task_id,
        "run_id": refs.run_id,
        "artifact_id": artifact_id,
        "sha256": str(item["metadata_hash"]),
        "sha256_verified": True,
        "media_type": _RESEARCH_LITERATURE_METADATA_MEDIA_TYPE,
        "literature_metadata": dict(item),
    }


def _bounded_artifact_title(title: str) -> str:
    prefix = "Crossref metadata: "
    maximum = 160 - len(prefix)
    if len(title) <= maximum:
        return prefix + title
    shortened = title[: maximum - 1].rstrip()
    if not shortened:
        raise ResearchError(
            "research.literature_metadata_invalid",
            "safe literature title cannot form a bounded Artifact title",
        )
    return prefix + shortened + "…"


def _require_lower_sha256(value: Any, label: str) -> str:
    observed = str(value or "")
    if re.fullmatch(r"[0-9a-f]{64}", observed) is None:
        raise ValueError(f"Research {label} must be a lowercase sha256")
    return observed


def _runtime_output_artifact_id(output_ref: Any) -> str:
    observed = str(output_ref or "")
    match = re.fullmatch(
        r"artifact:([A-Za-z0-9][A-Za-z0-9_.:-]{0,127})", observed,
    )
    if match is None:
        raise ValueError("Research runtime output_ref must be artifact:<id>")
    return match.group(1)


def _runtime_output_idempotency_key(
    runtime_request_id: Any, runtime_receipt_hash: Any,
) -> str:
    request_id = str(runtime_request_id or "")
    receipt_hash = _require_lower_sha256(
        runtime_receipt_hash, "runtime receipt hash",
    )
    if _RESEARCH_SAFE_ID.fullmatch(request_id) is None:
        raise ValueError("Research runtime request ID is invalid")
    return "research_lab:runtime-output:" + canonical_hash({
        "runtime_request_id": request_id,
        "runtime_receipt_hash": receipt_hash,
    })


def _require_aware_timestamp(value: Any, label: str) -> str:
    observed = str(value or "")
    try:
        parsed = datetime.fromisoformat(observed.replace("Z", "+00:00"))
    except ValueError as exc:
        raise ValueError(f"Research {label} must be a timezone-aware timestamp") from exc
    if parsed.tzinfo is None:
        raise ValueError(f"Research {label} must be a timezone-aware timestamp")
    return observed


def _timestamp(value: Mapping[str, Any]) -> str:
    for field in (
        "updated_at",
        "created_at",
        "recorded_at",
        "reviewed_at",
        "frozen_at",
        "invalidated_at",
    ):
        if value.get(field):
            return str(value[field])
    raise ValueError("Research domain record requires an immutable timestamp")


def _request_timestamp(request: Mapping[str, Any]) -> str:
    body = request.get("body")
    if isinstance(body, Mapping):
        for field in ("requested_at", "created_at", "updated_at"):
            if body.get(field):
                return str(body[field])
    raise ValueError("Research operation requires an immutable request timestamp")


def _utc_now() -> str:
    return datetime.now(timezone.utc).isoformat().replace("+00:00", "Z")


def _lease_is_live(value: Any) -> bool:
    try:
        lease = datetime.fromisoformat(str(value).replace("Z", "+00:00"))
    except (TypeError, ValueError):
        return False
    return lease.tzinfo is not None and lease > datetime.now(timezone.utc)


def migrate_research_local_execution_schema_v1(
    conn: sqlite3.Connection,
) -> None:
    """Upgrade a provisional local ledger without inventing terminal proof."""

    columns = {
        row["name"]
        for row in conn.execute(
            "PRAGMA table_info(template_core_research_local_executions_v1)"
        ).fetchall()
    }
    if not columns:
        return
    release_column_was_present = "launcher_release_requested_at" in columns
    legacy_identity_columns = tuple(
        column
        for column in ("launcher_identity_json", "identity_json")
        if column in columns
    )
    for column in (
        "output_identity_json", "output_identity_hash",
        "launcher_identity_json", "launcher_identity_hash",
        "launcher_release_requested_at",
        "terminal_receipt_json", "terminal_receipt_hash",
    ):
        if column not in columns:
            conn.execute(
                f"ALTER TABLE template_core_research_local_executions_v1 "
                f"ADD COLUMN {column} TEXT"
            )
    if not release_column_was_present and legacy_identity_columns:
        # Older launcher-bound rows cannot prove whether the inherited pipe
        # had already been released.  Treat every persisted launcher/target
        # identity as possibly side-effecting.  This conservative migration
        # prevents legacy in-flight work from being closed as pre-launch.
        identity_predicate = " OR ".join(
            f"{column} IS NOT NULL" for column in legacy_identity_columns
        )
        conn.execute(
            f"""UPDATE template_core_research_local_executions_v1
                SET launcher_release_requested_at=?
                WHERE launcher_release_requested_at IS NULL
                  AND ({identity_predicate})""",
            (_utc_now(),),
        )
    unsupported_legacy_target = (
        conn.execute(
            """SELECT COUNT(*)
               FROM template_core_research_local_executions_v1
               WHERE identity_json IS NOT NULL
                 AND launcher_identity_json IS NULL"""
        ).fetchone()[0]
        if "identity_json" in columns else 0
    )
    if unsupported_legacy_target:
        raise ValueError(
            "Legacy Research local target identity lacks a reconstructable launcher binding"
        )
    unsupported_legacy_output = (
        conn.execute(
            """SELECT COUNT(*)
               FROM template_core_research_local_executions_v1
               WHERE launcher_identity_json IS NOT NULL
                 AND output_identity_json IS NULL"""
        ).fetchone()[0]
        if "launcher_identity_json" in columns
        else 0
    )
    if unsupported_legacy_output:
        raise ValueError(
            "Legacy Research local launcher lacks a reconstructable output binding"
        )
    legacy_terminal = conn.execute(
        """SELECT COUNT(*)
           FROM template_core_research_local_executions_v1
           WHERE state IN ('completed','failed','cancelled','timed_out')
             AND terminal_receipt_json IS NULL"""
    ).fetchone()[0]
    if legacy_terminal:
        raise ValueError(
            "Legacy Research local terminal rows lack reconstructable evidence"
        )


def _run_plan_id(run_id: str, conn: sqlite3.Connection) -> str:
    row = conn.execute(
        "SELECT agent_plan_id FROM runs WHERE run_id=?", (run_id,)
    ).fetchone()
    return "" if row is None else str(row["agent_plan_id"] or "")


__all__ = [
    "GovernedResearchOperationsCore",
    "GovernedResearchUseCase",
    "RESEARCH_CORE_SCHEMA_SQL",
    "ResearchCoreAdapter",
    "migrate_research_local_execution_schema_v1",
]
