-- Allowed only for an empty install. Historical Quant records must be archived or restored.
DROP TABLE IF EXISTS quant_research_workflow_checkpoints;
DROP TABLE IF EXISTS quant_research_migration_operations;
DROP TABLE IF EXISTS quant_research_event_sequences;
DROP INDEX IF EXISTS idx_quant_records_run;
DROP INDEX IF EXISTS idx_quant_records_workspace_type;
DROP TABLE IF EXISTS quant_research_records;
DROP TABLE IF EXISTS quant_research_schema_migrations;
