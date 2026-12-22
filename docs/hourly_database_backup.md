# Monthly encrypted database backups

The scheduled workflow makes one encrypted PostgreSQL database backup each month at 03:17 UTC on the first day of the month. It streams a custom-format `pg_dump` directly through AES-256-GCM; plaintext database contents are not written to disk. The encrypted upload is staged, downloaded and checksum-verified, then replaces the stable latest object. A failed export or unverified staging upload leaves the previous latest object untouched.

The schedule remains disabled until its private settings are configured. In GitHub, open **Settings â†’ Secrets and variables â†’ Actions**.

## Required repository secrets

- `DATABASE_URL`: PostgreSQL URL for the production database. Prefer a dedicated read-only backup role with SELECT access to application tables and sequences.
- `BACKUP_BUCKET`: private S3-compatible bucket.
- `BACKUP_S3_ACCESS_KEY_ID` and `BACKUP_S3_SECRET_ACCESS_KEY`: credentials scoped to this bucket/prefix with upload, read/head, copy and delete permissions.
- `BACKUP_ENCRYPTION_KEY`: random 32-byte key, Base64 encoded. Generate locally with:
  `python -c "import base64,secrets; print(base64.b64encode(secrets.token_bytes(32)).decode())"`
- `BACKUP_S3_ENDPOINT_URL`: provider endpoint; leave empty for AWS S3, or enter the endpoint for R2/another S3-compatible provider.
- `BACKUP_S3_REGION`: the region required by the provider.

Optionally add repository variable `BACKUP_OBJECT_KEY`; the default is `cybercash/database/latest.pgdump.aesgcm`.

## Enable schedule

After adding the secrets, create repository variable `HOURLY_DB_BACKUP_ENABLED` with value `true`. The variable name is retained for compatibility with the existing repository configuration. The workflow runs at 03:17 UTC on the first day of each month. Until enabled, scheduled runs are skipped. After setup, run it once from **Actions â†’ Monthly encrypted database backup â†’ Run workflow** to confirm access and storage.

GitHub-hosted runner time and object storage may incur provider charges. Keep the encryption key in a separate password manager; the backup cannot be restored without it. Add a one-day object lifecycle rule for the `.staging/` prefix to remove orphaned encrypted staging objects if a runner is interrupted. Disable bucket versioning for this backup key if only one stored copy should be retained.

## Restore

Download the latest object through the storage provider's private console or CLI. Decrypt using the saved Base64 key, then validate with the matching `pg_restore --list` version in an isolated database environment. Do not restore over production without a separate recovery plan.
