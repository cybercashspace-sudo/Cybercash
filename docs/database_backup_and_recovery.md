# Database backup and recovery

Production wallet, ledger, transaction, and account records live in managed Aiven PostgreSQL. Do not treat the ignored local `test_cybercash.db` file or a source-code ZIP as a production-data backup.

## Current protection

- Aiven PostgreSQL automatic encrypted full backups are enabled. Aiven also archives write-ahead logs for point-in-time recovery.
- The active service has a primary and a running standby. A standby improves availability; it is not a substitute for backups.
- Aiven termination protection is enabled to reduce accidental service deletion.
- Aiven's documented backup retention for Business plans is 14 days. Confirm the current backup list and retention in the Aiven Console before relying on a recovery point.

## Recovery procedure

1. In Aiven Console, open the production PostgreSQL service and inspect **Backups**. Choose the last known good backup or point in time.
2. Restore by forking to a **new** PostgreSQL service. Never restore over the live production service.
3. Keep the application pointed at the existing database while the restored service is checked. Validate schema, user counts, wallet balances, ledger totals, and the latest transaction references against known records.
4. Only after the checks pass, update the backend's private `DATABASE_URL` to the restored service and redeploy. Keep the original database available until the new deployment and records are confirmed.
5. Record the recovery point and validation results without copying connection URLs, passwords, card data, PINs, or OTPs into logs or this repository.

## Regular checks

- Confirm a recent successful backup is visible in Aiven Console.
- Confirm the PostgreSQL service and standby are running and termination protection remains enabled.
- Review the configured retention after plan changes. Do not assume a local dump or app-level sync is current unless it has been restored and validated.

References: [Aiven PostgreSQL backups](https://aiven.io/docs/products/postgresql/concepts/pg-backups), [restore PostgreSQL from a backup](https://aiven.io/docs/products/postgresql/howto/restore-backup).
