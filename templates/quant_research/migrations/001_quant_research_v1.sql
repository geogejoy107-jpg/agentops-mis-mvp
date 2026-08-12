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
    project_id TEXT,
    run_id TEXT,
    payload_json TEXT NOT NULL,
    payload_hash TEXT NOT NULL,
    created_at TEXT NOT NULL,
    archived_at TEXT,
    PRIMARY KEY (workspace_id, domain_type, record_id)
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
    PRIMARY KEY (workspace_id, workflow_id)
);
CREATE TABLE IF NOT EXISTS quant_research_outbox (
    outbox_id TEXT PRIMARY KEY,
    workspace_id TEXT NOT NULL,
    template_id TEXT NOT NULL CHECK(template_id='quant_research'),
    event_id TEXT NOT NULL UNIQUE,
    event_type TEXT NOT NULL,
    schema_version TEXT NOT NULL,
    idempotency_key TEXT NOT NULL UNIQUE,
    correlation_id TEXT NOT NULL,
    sequence INTEGER NOT NULL,
    payload_hash TEXT NOT NULL,
    status TEXT NOT NULL CHECK(status IN ('pending','claimed','delivered','failed','dead_letter')),
    attempts INTEGER NOT NULL DEFAULT 0,
    next_attempt_at TEXT,
    delivery_receipt_hash TEXT,
    error_code TEXT,
    UNIQUE(workspace_id, correlation_id, sequence)
);
