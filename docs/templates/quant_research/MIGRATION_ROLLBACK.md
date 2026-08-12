# Quant migration, backup, upgrade and rollback

Initial domain schema version: `1`; template version: `1.0.0`.

The manifest binds `001_quant_research_v1.sql` by SHA-256. Shared lifecycle must
call `QuantTemplateMigrationAdapter`, make a verified SQLite backup when upgrading
existing state, execute once, read back schema version/row counts/hash, and use
the injected Core issuer for LifecycleReceipt. The adapter does not mint fake
Core Artifact/Audit/Run identities. Backup and migration transaction bindings
are persisted in the domain database and hash-verified after reopening the
process; in-memory state is never the recovery authority. Rollback of a fresh
empty install drops the domain tables.
Rollback refuses any non-empty history; restore the verified backup or archive
through the Core lifecycle instead.

Upgrade rules:

1. preview compatibility and data counts;
2. freeze writes and backup;
3. exact Core PreparedAction/Approval/action-hash readback and consume-once;
4. execute the exact checksum once;
5. verify all record/checkpoint hashes and archived readability;
6. activate and emit receipt;
7. on failure, restore backup, preserve the post-backup operation ledger, record
   an idempotent restore transaction, and read back before rollback receipt.

No migration copies MIS authority rows. Artifact bodies remain in Core evidence
storage and the domain database keeps immutable records plus opaque refs.
