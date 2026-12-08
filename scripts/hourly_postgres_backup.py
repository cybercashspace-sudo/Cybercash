#!/usr/bin/env python3
"""Hourly, encrypted PostgreSQL backup with a verified single latest object."""
from __future__ import annotations

import base64
import hashlib
import os
import secrets
import subprocess
import sys
import tempfile
import uuid
from dataclasses import dataclass
from pathlib import Path
from urllib.parse import parse_qs, unquote, urlsplit

from cryptography.hazmat.primitives.ciphers import Cipher, algorithms, modes

MAGIC = b"CCBK1"
NONCE_BYTES = 12
TAG_BYTES = 16
CHUNK_BYTES = 1024 * 1024
MULTIPART_COPY_LIMIT = 5 * 1024**3
COPY_PART_BYTES = 128 * 1024**2


class BackupError(RuntimeError):
    """Safe-to-display error that never includes credentials."""


@dataclass(frozen=True)
class PgConnection:
    host: str
    port: int
    username: str
    password: str
    database: str
    sslmode: str


def decode_encryption_key(encoded: str) -> bytes:
    try:
        key = base64.b64decode(encoded, validate=True)
    except Exception as exc:
        raise BackupError("The backup encryption key is not valid Base64.") from exc
    if len(key) != 32:
        raise BackupError("The backup encryption key must decode to exactly 32 bytes.")
    return key


def parse_postgres_url(value: str) -> PgConnection:
    try:
        parts = urlsplit(value.strip())
        schemes = {"postgres", "postgresql", "postgresql+asyncpg",
                   "postgresql+psycopg", "postgresql+psycopg2"}
        query = parse_qs(parts.query)
        sslmode = (query.get("sslmode") or query.get("ssl") or ["require"])[0].lower()
        if sslmode in {"1", "true", "yes"}:
            sslmode = "require"
        elif sslmode in {"0", "false", "no"}:
            sslmode = "disable"
        if (parts.scheme.lower() not in schemes or not parts.hostname
                or not parts.path.strip("/") or not parts.username
                or sslmode not in {"disable", "allow", "prefer", "require", "verify-ca", "verify-full"}):
            raise ValueError
        return PgConnection(
            host=parts.hostname,
            port=parts.port or 5432,
            username=unquote(parts.username),
            password=unquote(parts.password or ""),
            database=unquote(parts.path.lstrip("/")),
            sslmode=sslmode,
        )
    except Exception as exc:
        raise BackupError("DATABASE_URL must be a valid PostgreSQL URL with database and username.") from exc


def _pgpass_escape(value: str) -> str:
    return value.replace("\\", "\\\\").replace(":", "\\:")


def encrypt_stream(source, destination, key: bytes) -> tuple[int, str]:
    """Write CCBK1 || nonce || AES-256-GCM ciphertext || tag; return bytes and SHA-256."""
    nonce = secrets.token_bytes(NONCE_BYTES)
    encryptor = Cipher(algorithms.AES(key), modes.GCM(nonce)).encryptor()
    prefix = MAGIC + nonce
    destination.write(prefix)
    digest = hashlib.sha256(prefix)
    total = len(prefix)
    while True:
        block = source.read(CHUNK_BYTES)
        if not block:
            break
        encrypted = encryptor.update(block)
        destination.write(encrypted)
        digest.update(encrypted)
        total += len(encrypted)
    tail = encryptor.finalize()
    destination.write(tail)
    destination.write(encryptor.tag)
    digest.update(tail)
    digest.update(encryptor.tag)
    total += len(tail) + TAG_BYTES
    destination.flush()
    return total, digest.hexdigest()


def create_encrypted_dump(database_url: str, key: bytes, destination: Path,
                          pg_dump: str = "pg_dump") -> tuple[int, str]:
    conn = parse_postgres_url(database_url)
    with tempfile.NamedTemporaryFile(mode="w", encoding="utf-8", delete=False) as pgpass:
        pgpass.write(":".join(_pgpass_escape(v) for v in (
            conn.host, str(conn.port), conn.database, conn.username, conn.password
        )) + "\n")
        pgpass_path = pgpass.name
    try:
        try:
            os.chmod(pgpass_path, 0o600)
        except OSError:
            pass
        env = os.environ.copy()
        env["PGPASSFILE"] = pgpass_path
        env["PGSSLMODE"] = conn.sslmode
        env["PGCONNECT_TIMEOUT"] = "20"
        command = [
            pg_dump, "--format=custom", "--compress=6", "--no-owner",
            "--no-privileges", "--no-password", "--host", conn.host,
            "--port", str(conn.port), "--username", conn.username,
            "--dbname", conn.database,
        ]
        try:
            process = subprocess.Popen(
                command, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
                stdin=subprocess.DEVNULL, env=env,
            )
        except OSError as exc:
            raise BackupError("PostgreSQL backup tools could not be started.") from exc
        plain_bytes = 0
        try:
            assert process.stdout is not None
            class CountingReader:
                def read(self, size=-1):
                    nonlocal plain_bytes
                    block = process.stdout.read(size)
                    plain_bytes += len(block)
                    return block
            with destination.open("wb") as output:
                encrypted_size, checksum = encrypt_stream(CountingReader(), output, key)
                os.fsync(output.fileno())
            exit_code = process.wait()
        except BaseException:
            process.kill()
            process.wait()
            destination.unlink(missing_ok=True)
            raise
        if exit_code != 0 or plain_bytes == 0:
            destination.unlink(missing_ok=True)
            raise BackupError("PostgreSQL export failed; the previous backup was left untouched.")
        return encrypted_size, checksum
    finally:
        try:
            os.remove(pgpass_path)
        except OSError:
            pass


def _copy_to_latest(client, bucket: str, staged_key: str, latest_key: str,
                    size: int, metadata: dict[str, str]) -> None:
    source = {"Bucket": bucket, "Key": staged_key}
    if size <= MULTIPART_COPY_LIMIT:
        client.copy_object(
            Bucket=bucket, Key=latest_key, CopySource=source,
            Metadata=metadata, MetadataDirective="REPLACE",
            ContentType="application/octet-stream",
        )
        return
    part_size = max(COPY_PART_BYTES, (size + 9999) // 10000)
    upload = client.create_multipart_upload(
        Bucket=bucket, Key=latest_key, Metadata=metadata,
        ContentType="application/octet-stream",
    )
    upload_id = upload["UploadId"]
    completed = []
    try:
        offset = 0
        part = 1
        while offset < size:
            end = min(offset + part_size, size) - 1
            result = client.upload_part_copy(
                Bucket=bucket, Key=latest_key, UploadId=upload_id,
                PartNumber=part, CopySource=source,
                CopySourceRange=f"bytes={offset}-{end}",
            )
            completed.append({"PartNumber": part, "ETag": result["CopyPartResult"]["ETag"]})
            offset = end + 1
            part += 1
        client.complete_multipart_upload(
            Bucket=bucket, Key=latest_key, UploadId=upload_id,
            MultipartUpload={"Parts": completed},
        )
    except BaseException:
        try:
            client.abort_multipart_upload(Bucket=bucket, Key=latest_key, UploadId=upload_id)
        except Exception:
            pass
        raise


def _verify_object(client, bucket: str, key: str, size: int, checksum: str) -> bool:
    head = client.head_object(Bucket=bucket, Key=key)
    if head.get("ContentLength") != size or head.get("Metadata", {}).get("sha256") != checksum:
        return False
    response = client.get_object(Bucket=bucket, Key=key)
    digest = hashlib.sha256()
    body = response["Body"]
    try:
        while True:
            block = body.read(CHUNK_BYTES)
            if not block:
                break
            digest.update(block)
    finally:
        body.close()
    return digest.hexdigest() == checksum


def publish_backup(local_path: Path, size: int, checksum: str) -> None:
    try:
        import boto3
        from boto3.s3.transfer import TransferConfig
    except ImportError as exc:
        raise BackupError("Backup storage support is missing from the runner.") from exc

    bucket = os.getenv("BACKUP_BUCKET", "").strip()
    access = os.getenv("BACKUP_S3_ACCESS_KEY_ID", "").strip()
    secret = os.getenv("BACKUP_S3_SECRET_ACCESS_KEY", "").strip()
    if not bucket or not access or not secret:
        raise BackupError("Private object-storage bucket credentials are not configured.")
    endpoint = os.getenv("BACKUP_S3_ENDPOINT_URL", "").strip() or None
    region = os.getenv("BACKUP_S3_REGION", "").strip() or "us-east-1"
    latest = os.getenv("BACKUP_OBJECT_KEY", "").strip() or "cybercash/database/latest.pgdump.aesgcm"
    if latest.startswith("/") or ".." in latest.split("/"):
        raise BackupError("BACKUP_OBJECT_KEY must be a relative object key.")
    parent = latest.rsplit("/", 1)[0] if "/" in latest else ""
    staged = (parent + "/" if parent else "") + ".staging/" + uuid.uuid4().hex + ".pgdump.aesgcm"
    client = boto3.client(
        "s3", endpoint_url=endpoint, region_name=region,
        aws_access_key_id=access, aws_secret_access_key=secret,
    )
    metadata = {"sha256": checksum, "backup-format": "CCBK1-AES256-GCM"}
    staged_uploaded = False
    try:
        client.upload_file(
            str(local_path), bucket, staged,
            ExtraArgs={"Metadata": metadata, "ContentType": "application/octet-stream"},
            Config=TransferConfig(multipart_threshold=64 * 1024**2, max_concurrency=2),
        )
        staged_uploaded = True
        if not _verify_object(client, bucket, staged, size, checksum):
            raise BackupError("Encrypted staging backup failed integrity verification; previous copy kept.")
        _copy_to_latest(client, bucket, staged, latest, size, metadata)
        if not _verify_object(client, bucket, latest, size, checksum):
            raise BackupError("Published backup failed integrity verification; check storage before the next run.")
        client.delete_object(Bucket=bucket, Key=staged)
        staged_uploaded = False
        print(f"Verified encrypted database backup stored at {latest} ({size} bytes).")
    finally:
        if staged_uploaded:
            try:
                client.delete_object(Bucket=bucket, Key=staged)
            except Exception:
                pass


def main() -> int:
    url = os.getenv("DATABASE_URL", "").strip()
    if not url:
        print("Backup configuration incomplete: set DATABASE_URL as a protected GitHub Actions secret.", file=sys.stderr)
        return 2
    try:
        key = decode_encryption_key(os.getenv("BACKUP_ENCRYPTION_KEY", ""))
        fd, name = tempfile.mkstemp(prefix="cybercash-backup-", suffix=".enc")
        os.close(fd)
        path = Path(name)
        try:
            size, checksum = create_encrypted_dump(url, key, path)
            publish_backup(path, size, checksum)
        finally:
            path.unlink(missing_ok=True)
        return 0
    except BackupError as exc:
        print(f"Database backup not published: {exc}", file=sys.stderr)
        return 1
    except Exception:
        print("Database backup not published because storage or integrity verification failed; the previous copy remains available.", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
