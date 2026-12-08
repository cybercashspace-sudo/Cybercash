import base64
import io
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'scripts'))

from cryptography.hazmat.primitives.ciphers.aead import AESGCM

from hourly_postgres_backup import (
    MAGIC, BackupError, decode_encryption_key, encrypt_stream, parse_postgres_url,
)


class BackupTests(unittest.TestCase):
    def test_stream_encryption_round_trip(self):
        key = bytes(range(32))
        plain = b"synthetic-only database fixture\x00" * 500
        encrypted = io.BytesIO()
        size, checksum = encrypt_stream(io.BytesIO(plain), encrypted, key)
        blob = encrypted.getvalue()
        self.assertEqual(size, len(blob))
        self.assertEqual(len(checksum), 64)
        self.assertTrue(blob.startswith(MAGIC))
        nonce_start = len(MAGIC)
        nonce = blob[nonce_start:nonce_start + 12]
        recovered = AESGCM(key).decrypt(nonce, blob[nonce_start + 12:], None)
        self.assertEqual(recovered, plain)

    def test_encryption_key_is_32_bytes(self):
        encoded = base64.b64encode(bytes(range(32))).decode()
        self.assertEqual(decode_encryption_key(encoded), bytes(range(32)))
        with self.assertRaises(BackupError):
            decode_encryption_key(base64.b64encode(b"short").decode())

    def test_postgres_url_and_encoded_password(self):
        parsed = parse_postgres_url(
            "postgresql+asyncpg://backup_user:p%40ss%3Aword@db.example:6543/cybercash?sslmode=verify-full"
        )
        self.assertEqual((parsed.host, parsed.port), ("db.example", 6543))
        self.assertEqual(parsed.username, "backup_user")
        self.assertEqual(parsed.password, "p@ss:word")
        self.assertEqual(parsed.database, "cybercash")
        self.assertEqual(parsed.sslmode, "verify-full")

    def test_reject_non_postgres_url(self):
        with self.assertRaises(BackupError):
            parse_postgres_url("sqlite:///private.db")


if __name__ == "__main__":
    unittest.main()
