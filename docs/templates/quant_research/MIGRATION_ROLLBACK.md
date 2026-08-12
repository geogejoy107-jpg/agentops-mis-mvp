# Quant migration, backup, upgrade and rollback

Initial domain schema version: `1`; template version: `1.0.0`.

The manifest binds `001_quant_research_v1.sql` by SHA-256. Shared lifecycle must
call migration preview, make a verified SQLite backup when upgrading existing
state, execute once, read back schema version/row counts/hash, and create a Core
LifecycleReceipt. Rollback of a fresh empty install drops the domain tables.
Rollback refuses any non-empty history; restore the verified backup or archive
through the Core lifecycle instead.

Upgrade rules:

1. preview compatibility and data counts;
2. freeze writes and backup;
3. Core Approval;
4. execute the exact checksum once;
5. verify all record/checkpoint hashes and archived readability;
6. activate and emit receipt;
7. on failure, restore backup and read back before rollback receipt.

No migration copies MIS authority rows or stores raw evidence bodies.
