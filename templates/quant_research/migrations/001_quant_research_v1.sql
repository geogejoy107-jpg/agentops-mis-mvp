-- Quant Research v1 domain-only persistence. MIS Core objects remain references.
CREATE TABLE IF NOT EXISTS quant_research_schema_migrations (
    version INTEGER PRIMARY KEY,
    checksum TEXT NOT NULL,
    applied_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS quant_research_records (
    domain_type TEXT NOT NULL,
    record_id TEXT NOT NULL,
    workspace_id TEXT NOT NULL,
    project_id TEXT NOT NULL,
    run_id TEXT,
    payload_json TEXT NOT NULL,
    payload_hash TEXT NOT NULL,
    created_at TEXT NOT NULL,
    archived_at TEXT,
    PRIMARY KEY (workspace_id, project_id, domain_type, record_id)
);
CREATE INDEX IF NOT EXISTS idx_quant_records_workspace_type
    ON quant_research_records(workspace_id, domain_type, created_at);
CREATE INDEX IF NOT EXISTS idx_quant_records_run
    ON quant_research_records(run_id, domain_type);
CREATE TABLE IF NOT EXISTS quant_research_workflow_checkpoints (
    workflow_id TEXT NOT NULL,
    workspace_id TEXT NOT NULL,
    project_id TEXT NOT NULL,
    run_id TEXT NOT NULL,
    phase TEXT NOT NULL,
    state_json TEXT NOT NULL,
    state_hash TEXT NOT NULL,
    version INTEGER NOT NULL,
    updated_at TEXT NOT NULL,
    PRIMARY KEY (workspace_id, project_id, workflow_id)
);
CREATE TABLE IF NOT EXISTS quant_research_migration_operations (
    operation_id TEXT PRIMARY KEY,
    workspace_id TEXT NOT NULL,
    kind TEXT NOT NULL CHECK(kind IN ('backup','transaction')),
    payload_json TEXT NOT NULL,
    payload_hash TEXT NOT NULL,
    created_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS quant_research_event_sequences (
    workspace_id TEXT NOT NULL,
    correlation_id TEXT NOT NULL,
    next_sequence INTEGER NOT NULL,
    PRIMARY KEY (workspace_id, correlation_id)
);
