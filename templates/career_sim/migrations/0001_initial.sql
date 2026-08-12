-- career_sim domain schema v1; MIS Core identifiers remain references only.
BEGIN IMMEDIATE;
CREATE TABLE IF NOT EXISTS career_episodes (
    episode_id TEXT PRIMARY KEY,
    workspace_id TEXT NOT NULL,
    profile_id TEXT NOT NULL,
    profile_version TEXT NOT NULL,
    profile_json TEXT NOT NULL,
    seed INTEGER NOT NULL,
    episode_version TEXT NOT NULL,
    simulator_version TEXT NOT NULL,
    simulator_acceptance_kind TEXT NOT NULL,
    status TEXT NOT NULL CHECK(status IN ('running','terminated','archived')),
    initial_snapshot_json TEXT NOT NULL,
    latest_snapshot_json TEXT NOT NULL,
    latest_state_hash TEXT NOT NULL,
    latest_month INTEGER NOT NULL,
    model_cost_usd REAL NOT NULL DEFAULT 0,
    model_calls INTEGER NOT NULL DEFAULT 0,
    core_project_id TEXT NOT NULL,
    core_task_id TEXT NOT NULL,
    core_plan_id TEXT NOT NULL,
    core_run_id TEXT NOT NULL,
    row_version INTEGER NOT NULL DEFAULT 1
);
CREATE INDEX IF NOT EXISTS idx_career_episode_workspace
  ON career_episodes(workspace_id, status, episode_id);

CREATE TABLE IF NOT EXISTS career_steps (
    episode_id TEXT NOT NULL REFERENCES career_episodes(episode_id),
    month INTEGER NOT NULL,
    idempotency_key TEXT NOT NULL,
    action_hash TEXT NOT NULL,
    previous_state_hash TEXT NOT NULL,
    state_hash TEXT NOT NULL,
    action_json TEXT NOT NULL,
    snapshot_json TEXT NOT NULL,
    receipt_json TEXT NOT NULL,
    model_cost_usd REAL NOT NULL DEFAULT 0,
    model_calls INTEGER NOT NULL DEFAULT 0,
    runtime_receipt_id TEXT NOT NULL,
    core_event_id TEXT,
    PRIMARY KEY(episode_id, month),
    UNIQUE(episode_id, idempotency_key)
);

CREATE TABLE IF NOT EXISTS career_schema_receipts (
    migration_id TEXT PRIMARY KEY,
    schema_version INTEGER NOT NULL,
    migration_hash TEXT NOT NULL,
    reversible INTEGER NOT NULL CHECK(reversible IN (0,1))
);

CREATE TABLE IF NOT EXISTS career_outbox (
    outbox_id TEXT PRIMARY KEY,
    episode_id TEXT NOT NULL REFERENCES career_episodes(episode_id),
    month INTEGER NOT NULL,
    workspace_id TEXT NOT NULL,
    idempotency_key TEXT NOT NULL UNIQUE,
    payload_json TEXT NOT NULL,
    payload_hash TEXT NOT NULL,
    status TEXT NOT NULL CHECK(status IN ('pending','delivered','failed','dead_letter')) DEFAULT 'pending',
    attempts INTEGER NOT NULL DEFAULT 0,
    core_event_id TEXT,
    last_error_code TEXT,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL,
    UNIQUE(episode_id, month)
);
CREATE INDEX IF NOT EXISTS idx_career_outbox_delivery
  ON career_outbox(status, episode_id, month);

CREATE TABLE IF NOT EXISTS career_official_operations (
    episode_id TEXT NOT NULL REFERENCES career_episodes(episode_id),
    month INTEGER NOT NULL,
    idempotency_key TEXT NOT NULL,
    action_hash TEXT NOT NULL,
    request_hash TEXT NOT NULL,
    status TEXT NOT NULL CHECK(status IN ('launching','uncertain','completed','failed')),
    receipt_id TEXT,
    attempts INTEGER NOT NULL DEFAULT 0,
    last_error_code TEXT,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL,
    PRIMARY KEY(episode_id, idempotency_key),
    UNIQUE(episode_id, month)
);
