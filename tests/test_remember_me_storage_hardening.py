from pathlib import Path
import logging
import sys
import threading
from types import ModuleType

import storage
from core.logger import StructuredFormatter


def test_java_bytes_uses_supported_pyjnius_byte_conversion():
    assert storage._java_bytes(b"\x00\x7f\x80\xff") == b"\x00\x7f\x80\xff"


def test_android_keystore_does_not_import_jarray(monkeypatch):
    calls = {}
    expected_key = object()

    class _Store:
        def load(self, *_args):
            return None

        def getKey(self, *_args):
            return None

    class _KeyStore:
        @staticmethod
        def getInstance(_name):
            return _Store()

    class _Builder:
        def __init__(self, _alias, _purposes):
            pass

        def setBlockModes(self, values):
            calls["block_modes"] = values

        def setEncryptionPaddings(self, values):
            calls["paddings"] = values

        def setRandomizedEncryptionRequired(self, _required):
            return None

        def build(self):
            return object()

    class _Generator:
        @staticmethod
        def getInstance(*_args):
            return _Generator()

        def init(self, _spec):
            return None

        def generateKey(self):
            return expected_key

    class _Properties:
        PURPOSE_ENCRYPT = 1
        PURPOSE_DECRYPT = 2
        BLOCK_MODE_GCM = "GCM"
        ENCRYPTION_PADDING_NONE = "NoPadding"

    classes = {
        "java.security.KeyStore": _KeyStore,
        "javax.crypto.KeyGenerator": _Generator,
        "android.security.keystore.KeyProperties": _Properties,
        "android.security.keystore.KeyGenParameterSpec$Builder": _Builder,
    }
    fake_jnius = ModuleType("jnius")
    fake_jnius.autoclass = classes.__getitem__
    monkeypatch.setitem(sys.modules, "jnius", fake_jnius)

    assert storage._android_keystore_key() is expected_key
    assert calls["block_modes"] == ["GCM"]
    assert calls["paddings"] == ["NoPadding"]


def test_android_keystore_reports_the_exact_key_configuration_stage(monkeypatch):
    class _JavaFailure(Exception):
        classname = "android.security.keystore.InvalidAlgorithmParameterException"

    class _Store:
        def load(self, *_args):
            return None

        def getKey(self, *_args):
            return None

    class _KeyStore:
        @staticmethod
        def getInstance(_name):
            return _Store()

    class _Builder:
        def __init__(self, _alias, _purposes):
            pass

        def setBlockModes(self, _values):
            raise _JavaFailure("do not expose exception details")

    class _Generator:
        @staticmethod
        def getInstance(*_args):
            raise AssertionError("generator must not load after block-mode failure")

    class _Properties:
        PURPOSE_ENCRYPT = 1
        PURPOSE_DECRYPT = 2
        BLOCK_MODE_GCM = "GCM"
        ENCRYPTION_PADDING_NONE = "NoPadding"

    classes = {
        "java.security.KeyStore": _KeyStore,
        "javax.crypto.KeyGenerator": _Generator,
        "android.security.keystore.KeyProperties": _Properties,
        "android.security.keystore.KeyGenParameterSpec$Builder": _Builder,
    }
    fake_jnius = ModuleType("jnius")
    fake_jnius.autoclass = classes.__getitem__
    monkeypatch.setitem(sys.modules, "jnius", fake_jnius)

    try:
        storage._android_keystore_key()
    except storage._SecureStorageFailure as exc:
        assert exc.stage == "configure AES-GCM Keystore block mode"
        assert exc.error_type == "InvalidAlgorithmParameterException"
    else:
        raise AssertionError("Keystore configuration failure was not reported")


def test_keystore_failure_stage_survives_safe_log_formatter(monkeypatch):
    captured = {}

    class _CaptureLogger:
        def error(self, message, *args):
            captured["message"] = message
            captured["args"] = args

    monkeypatch.setattr(storage, "_LOGGER", _CaptureLogger())
    failure = storage._SecureStorageFailure(
        "create AES-GCM Keystore key", "SecurityException"
    )
    storage._log_storage_failure("write", "ignored", failure)

    record = logging.LogRecord(
        "cybercash.storage",
        logging.ERROR,
        __file__,
        1,
        captured["message"],
        captured["args"],
        None,
    )
    formatted = StructuredFormatter().format(record)

    assert "create AES-GCM Keystore key" in formatted
    assert "SecurityFailure" in formatted
    assert "Something went wrong on the server" not in formatted


def test_concurrent_atomic_writes_use_unique_temp_files(tmp_path, monkeypatch):
    target = tmp_path / "session.json"
    payloads = [bytes([index]) * 2048 for index in range(1, 9)]
    writers = [
        threading.Thread(target=storage._atomic_write, args=(str(target), payload))
        for payload in payloads
    ]

    for writer in writers:
        writer.start()
    for writer in writers:
        writer.join(timeout=3)

    assert all(not writer.is_alive() for writer in writers)
    assert target.read_bytes() in payloads
    assert list(Path(tmp_path).glob("session.json.*.tmp")) == []


def test_auth_clear_keeps_remembered_number_and_preference(monkeypatch):
    data = {
        "access_token": "private-token",
        "refresh_token": "private-refresh",
        "user": {"id": 42},
        "expires_at": 123.0,
        "remember_me_enabled": True,
        "remember_me": {"momo": "0241234567", "first_name": "Ama"},
        "pin": "1234",
    }
    monkeypatch.setattr(storage, "_read_secure_data", lambda: dict(data))

    def write(updated):
        data.clear()
        data.update(updated)
        return True

    monkeypatch.setattr(storage, "_write_secure_data", write)

    assert storage.clear_auth_data() is True
    assert not {"access_token", "refresh_token", "user", "expires_at", "pin"} & data.keys()
    assert data["remember_me_enabled"] is True
    assert data["remember_me"]["momo"] == "0241234567"
