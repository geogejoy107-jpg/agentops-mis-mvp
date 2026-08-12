# Operations, migration and recovery

## Install/migrate

`CareerStore.migration_preview()` reports current/target version, dry-run,
backup requirement, reversibility and silent-data-loss denial. `migrate()`
backs up any existing database, applies the checksum-pinned SQL, writes a
migration receipt, then checks SQLite integrity, foreign keys, schema version
and required tables.
Compatibility ALTER statements are injected after the migration's own
`BEGIN IMMEDIATE`, so DDL, schema creation, receipt and user-version updates
share one rollback boundary. Any SQL execution exception restores the verified
pre-migration backup before returning a stable migration failure; fault
injection proves there are no partial columns and the historical user version
is retained.

`CareerTemplateMigrationAdapter` implements the frozen `TemplateMigrationPort`
dry-run, backup, apply-once, readback, rollback, restore and receipt methods.
Any schema/checksum readback failure fails the migration. Template lifecycle
authority remains in the shared Template Runtime.

## Restart/reconcile

1. Reopen `CareerStore` on the same database.
2. Construct `CareerSimService`.
3. Call `resume` with matching workspace and Run permission.
4. The service loads the pinned profile and latest snapshot, verifies its state
   hash and simulator version, and reconstructs the executor.
5. Retry with the original idempotency key. A committed step returns the stored
   receipt; an uncommitted step executes once.

## Backup/restore/rollback

Backup uses SQLite's online backup API and validates integrity and schema before
returning SHA-256/size/version receipt. Restore requires the expected SHA-256,
validates the source read-only, copies to a same-directory temporary file, then
atomically replaces the target and reads it back. An upgrade rollback supplies
the pre-migration backup's recorded historical `expected_user_version`.

## Health and alerts

Health is `degraded`, not `ready`, while the official simulator is unavailable.
Alert on SQLite integrity/foreign-key failure, shared-Core event readback
failures, state conflicts, replay divergence, official adapter timeouts and cost budget
denials. Structured evidence uses IDs/hashes/counts; raw prompts, responses,
credentials and private records are omitted.
