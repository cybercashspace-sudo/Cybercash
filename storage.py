import os
import base64
import json
import hashlib
import logging
import re
import time
import threading
import uuid
from functools import wraps
from kivy.app import App

try:
    from cryptography.fernet import Fernet
except Exception:
    Fernet = None

TOKEN_EXPIRY_SKEW_SECONDS = 30
_STORAGE_LOCK = threading.RLock()
KEY_FILE = ".storage.key"
_LOGGER = logging.getLogger("cybercash.storage")


class _SecureStorageFailure(RuntimeError):
    """Carries only a safe operation stage and exception class."""

    def __init__(self, stage: str, error_type: str):
        super().__init__("Secure storage operation failed")
        self.stage = stage
        self.error_type = error_type


def _safe_exception_type(error: Exception) -> str:
    """Return only a Java/Python exception class name, never its message."""
    java_name = getattr(error, "classname", None)
    if isinstance(java_name, str) and java_name:
        candidate = java_name.rsplit(".", 1)[-1].rsplit("$", 1)[-1]
        if candidate.isascii() and candidate.replace("_", "").isalnum():
            return candidate
    return type(error).__name__


def _log_storage_failure(operation: str, stage: str, error: Exception) -> None:
    """Log an actionable failure location without logging stored data or URLs."""
    if isinstance(error, _SecureStorageFailure):
        stage = error.stage
        error_type = error.error_type
    else:
        error_type = type(error).__name__
    # The application log formatter intentionally hides text containing
    # "error" or "exception". Normalize only the class suffix so its safe
    # failure category and operation stage remain visible in logcat.
    for suffix in ("Exception", "Error"):
        if error_type.endswith(suffix):
            error_type = f"{error_type[:-len(suffix)]}Failure"
            break
    error_type = "".join(
        char for char in error_type if char.isascii() and (char.isalnum() or char == "_")
    ) or "UnknownFailure"
    _LOGGER.error(
        "Secure session %s failed during %s (%s).",
        operation,
        stage,
        error_type,
    )

def _session_store_path() -> str:
    app = App.get_running_app()
    if app is not None:
        user_data_dir = str(getattr(app, "user_data_dir", "") or "").strip()
        if user_data_dir:
            return os.path.join(user_data_dir, "session.json")
    return os.path.join(os.path.dirname(os.path.abspath(__file__)), "session.json")


def _is_android() -> bool:
    try:
        from kivy.utils import platform
        return platform == "android"
    except Exception:
        return False


def _java_bytes(value: bytes):
    # PyJNIus automatically converts Python bytes to Java byte[] arguments.
    # It does not export a `jarray` helper; importing one raises ImportError.
    return bytes(value)


def _python_bytes(value) -> bytes:
    return bytes(int(byte) & 0xFF for byte in value)


def _android_keystore_key():
    """Load or create a non-exportable AES key in Android Keystore."""
    stage = "import PyJNIus bridge"
    try:
        from jnius import autoclass

        stage = "load Java KeyStore class"
        KeyStore = autoclass("java.security.KeyStore")
        stage = "load Java KeyGenerator class"
        KeyGenerator = autoclass("javax.crypto.KeyGenerator")
        stage = "load Android KeyProperties class"
        KeyProperties = autoclass("android.security.keystore.KeyProperties")
        stage = "load Android key specification builder"
        Builder = autoclass("android.security.keystore.KeyGenParameterSpec$Builder")

        alias = "org.cybercash.session.aesgcm.v1"
        stage = "open Android Keystore"
        keystore = KeyStore.getInstance("AndroidKeyStore")
        keystore.load(None, None)
        key = keystore.getKey(alias, None)
        if key is not None:
            return key

        stage = "configure AES-GCM Keystore key purposes"
        purposes = KeyProperties.PURPOSE_ENCRYPT | KeyProperties.PURPOSE_DECRYPT
        builder = Builder(alias, purposes)
        stage = "configure AES-GCM Keystore block mode"
        # These Android builder methods are Java varargs (String...). Pass
        # each string directly so PyJNIus packs the varargs as String[],
        # instead of treating a Python list as one nested array argument.
        builder.setBlockModes(str(KeyProperties.BLOCK_MODE_GCM))
        stage = "configure AES-GCM Keystore padding"
        builder.setEncryptionPaddings(
            str(KeyProperties.ENCRYPTION_PADDING_NONE)
        )
        # Android Keystore requires randomized IVs for AES-GCM by default.
        # Keep the requirement explicit so the persisted phone remains
        # protected by authenticated encryption on every supported device.
        stage = "require randomized AES-GCM encryption"
        builder.setRandomizedEncryptionRequired(True)
        stage = "load Android AES key generator"
        generator = KeyGenerator.getInstance("AES", "AndroidKeyStore")
        stage = "initialize Android AES key generator"
        generator.init(builder.build())
        stage = "generate Android AES Keystore key"
        return generator.generateKey()
    except Exception as exc:
        raise _SecureStorageFailure(stage, _safe_exception_type(exc)) from None


def _android_encrypt(raw: bytes) -> bytes:
    stage = "import PyJNIus bridge"
    try:
        from jnius import autoclass

        stage = "load Java Cipher class"
        Cipher = autoclass("javax.crypto.Cipher")
        stage = "load Android Base64 class"
        JavaBase64 = autoclass("android.util.Base64")
        stage = "initialize AES-GCM encryption"
        cipher = Cipher.getInstance("AES/GCM/NoPadding")
        cipher.init(Cipher.ENCRYPT_MODE, _android_keystore_key())
        iv = _python_bytes(cipher.getIV())
        stage = "encrypt session record"
        encrypted = _python_bytes(cipher.doFinal(_java_bytes(raw)))
        stage = "encode encrypted session record"
        encoded_iv = str(JavaBase64.encodeToString(_java_bytes(iv), JavaBase64.NO_WRAP)).strip()
        encoded_data = str(JavaBase64.encodeToString(_java_bytes(encrypted), JavaBase64.NO_WRAP)).strip()
        return ("CCKS1:" + encoded_iv + ":" + encoded_data).encode("ascii")
    except Exception as exc:
        if isinstance(exc, _SecureStorageFailure):
            raise
        raise _SecureStorageFailure(stage, _safe_exception_type(exc)) from None


def _android_decrypt(payload: bytes) -> bytes:
    stage = "import PyJNIus bridge"
    try:
        from jnius import autoclass

        stage = "load Java Cipher class"
        Cipher = autoclass("javax.crypto.Cipher")
        stage = "load Java GCMParameterSpec class"
        GCMParameterSpec = autoclass("javax.crypto.spec.GCMParameterSpec")
        stage = "load Android Base64 class"
        JavaBase64 = autoclass("android.util.Base64")
        stage = "decode encrypted session record"
        fields = payload.decode("ascii").split(":", 2)
        if len(fields) != 3 or fields[0] != "CCKS1":
            raise ValueError("Unsupported encrypted session format")
        iv = _python_bytes(JavaBase64.decode(fields[1], JavaBase64.NO_WRAP))
        encrypted = _python_bytes(JavaBase64.decode(fields[2], JavaBase64.NO_WRAP))
        stage = "initialize AES-GCM decryption"
        cipher = Cipher.getInstance("AES/GCM/NoPadding")
        cipher.init(Cipher.DECRYPT_MODE, _android_keystore_key(), GCMParameterSpec(128, _java_bytes(iv)))
        stage = "decrypt session record"
        return _python_bytes(cipher.doFinal(_java_bytes(encrypted)))
    except Exception as exc:
        if isinstance(exc, _SecureStorageFailure):
            raise
        raise _SecureStorageFailure(stage, _safe_exception_type(exc)) from None


def _atomic_write(path: str, payload: bytes) -> None:
    os.makedirs(os.path.dirname(path), exist_ok=True)
    temporary_path = f"{path}.{os.getpid()}.{threading.get_ident()}.{uuid.uuid4().hex}.tmp"
    try:
        with open(temporary_path, "xb") as handle:
            handle.write(payload)
            handle.flush()
            os.fsync(handle.fileno())
        try:
            os.chmod(temporary_path, 0o600)
        except OSError:
            pass
        os.replace(temporary_path, path)
    finally:
        try:
            if os.path.exists(temporary_path):
                os.remove(temporary_path)
        except OSError:
            pass


def _read_secure_data() -> dict:
    stage = "resolve session location"
    path = _session_store_path()
    if not os.path.exists(path):
        return {}

    try:
        stage = "read encrypted session record"
        with open(path, "rb") as handle:
            encrypted_data = handle.read()
        if _is_android():
            if encrypted_data.startswith(b"CCKS1:"):
                stage = "Android Keystore decryption"
                plaintext = _android_decrypt(encrypted_data)
                try:
                    os.remove(os.path.join(os.path.dirname(path), KEY_FILE))
                except OSError:
                    pass
            else:
                # Migrate the previous app's local JSON session once into
                # Android Keystore encryption, then remove its adjacent key.
                stage = "legacy session migration"
                try:
                    legacy_key_path = os.path.join(os.path.dirname(path), KEY_FILE)
                    if Fernet is not None and os.path.exists(legacy_key_path):
                        with open(legacy_key_path, "rb") as key_handle:
                            legacy_key = key_handle.read()
                        plaintext = Fernet(legacy_key).decrypt(encrypted_data)
                    else:
                        plaintext = encrypted_data
                    payload = json.loads(plaintext.decode("utf-8"))
                    if not isinstance(payload, dict):
                        raise ValueError("Invalid legacy session")
                    _atomic_write(path, _android_encrypt(json.dumps(payload).encode("utf-8")))
                    try:
                        os.remove(legacy_key_path)
                    except OSError:
                        pass
                    return payload
                except Exception as exc:
                    _log_storage_failure("migration", stage, exc)
                    # If migration cannot encrypt an old session, discard it
                    # so legacy plaintext credentials are not left on disk.
                    if not encrypted_data.startswith(b"CCKS1:"):
                        try:
                            os.remove(path)
                        except OSError:
                            pass
                        try:
                            os.remove(os.path.join(os.path.dirname(path), KEY_FILE))
                        except OSError:
                            pass
                    return {}
        else:
            if Fernet is None:
                return {}
            key_path = os.path.join(os.path.dirname(path), KEY_FILE)
            if not os.path.exists(key_path):
                return {}
            with open(key_path, "rb") as key_handle:
                plaintext = Fernet(key_handle.read()).decrypt(encrypted_data)

        stage = "decode session record"
        payload = json.loads(plaintext.decode("utf-8"))
        return payload if isinstance(payload, dict) else {}
    except Exception as exc:
        _log_storage_failure("read", stage, exc)
        return {}


def _write_secure_data(data: dict) -> bool:
    stage = "serialize session data"
    try:
        plaintext = json.dumps(data, separators=(",", ":")).encode("utf-8")
        stage = "resolve session location"
        path = _session_store_path()
        if _is_android():
            stage = "Android Keystore encryption"
            encrypted = _android_encrypt(plaintext)
            stage = "atomic encrypted session write"
            _atomic_write(path, encrypted)
            return True
        if Fernet is None:
            _LOGGER.error("Secure session write failed: encryption support is unavailable.")
            return False
        key_path = os.path.join(os.path.dirname(path), KEY_FILE)
        if os.path.exists(key_path):
            stage = "read local encryption key"
            with open(key_path, "rb") as key_handle:
                key = key_handle.read()
        else:
            key = Fernet.generate_key()
            stage = "write local encryption key"
            os.makedirs(os.path.dirname(key_path), exist_ok=True)
            _atomic_write(key_path, key)
        stage = "encrypt session record"
        _atomic_write(path, Fernet(key).encrypt(plaintext))
        return True
    except Exception as exc:
        # Fail closed: do not write tokens or profile data unencrypted.
        _log_storage_failure("write", stage, exc)
        return False
def save_token(token: str):
    try:
        data = _read_secure_data()
        data["access_token"] = str(token or "")
        _write_secure_data(data)
    except Exception:
        return


def clear_token():
    save_token("")


def save_refresh_token(refresh_token: str):
    try:
        data = _read_secure_data()
        data["refresh_token"] = str(refresh_token or "")
        _write_secure_data(data)
    except Exception:
        return


def get_refresh_token() -> str:
    try:
        data = _read_secure_data()
        return str(data.get("refresh_token", "") or "").strip()
    except Exception:
        return ""


def clear_refresh_token():
    save_refresh_token("")


def save_user(user: dict | None):
    try:
        data = _read_secure_data()
        data["user"] = user if isinstance(user, dict) else {}
        _write_secure_data(data)
    except Exception:
        pass


def get_user() -> dict:
    data = _read_secure_data()
    user = data.get("user", {})
    return user if isinstance(user, dict) else {}


def clear_user():
    save_user({})


def save_session_expiry(expires_at):
    try:
        data = _read_secure_data()
        if expires_at in {None, ""}:
            data.pop("expires_at", None)
        else:
            data["expires_at"] = float(expires_at)
        _write_secure_data(data)
    except Exception:
        pass


def get_session_expiry():
    data = _read_secure_data()
    expires_at = data.get("expires_at")
    if expires_at in {None, ""}:
        return None
    try:
        return float(expires_at)
    except Exception:
        return None


def clear_session_expiry():
    save_session_expiry(None)


def save_remember_me(momo: str, first_name: str = "") -> bool:
    try:
        data = _read_secure_data()
        data["remember_me"] = {
            "momo": str(momo or "").strip(),
            "first_name": str(first_name or "").strip(),
        }
        data["remember_me_enabled"] = True
        # Remove credentials left by older versions.
        data.pop("pin", None)
        data["remember_me"].pop("biometric_enabled", None)
        return _write_secure_data(data) is True
    except Exception:
        return False


def get_remember_me() -> dict:
    data = _read_secure_data()
    remembered = data.get("remember_me", {})
    if not isinstance(remembered, dict):
        remembered = {}

    # Preserve compatibility with older session files that used top-level keys.
    legacy = {
        "momo": data.get("momo", ""),
        "first_name": data.get("first_name", ""),
    }
    result = {
        "momo": str(remembered.get("momo", legacy["momo"]) or "").strip(),
        "first_name": str(remembered.get("first_name", legacy["first_name"]) or "").strip(),
    }
    if "pin" in remembered or "pin" in data or "biometric_enabled" in remembered:
        remembered.pop("pin", None)
        remembered.pop("biometric_enabled", None)
        data.pop("pin", None)
        if isinstance(data.get("remember_me"), dict):
            data["remember_me"] = remembered
        _write_secure_data(data)
    return result


def clear_auth_data() -> bool:
    """Clear credentials atomically while retaining the Remember Me choice and number."""
    try:
        data = _read_secure_data()
        for key in ("access_token", "refresh_token", "user", "expires_at", "pin"):
            data.pop(key, None)
        return _write_secure_data(data) is True
    except Exception:
        return False


def clear_remember_me() -> bool:
    try:
        data = _read_secure_data()
        data.pop("remember_me", None)
        data.pop("momo", None)
        data.pop("first_name", None)
        data.pop("pin", None)
        data["remember_me_enabled"] = False
        return _write_secure_data(data) is True
    except Exception:
        return False


def get_remember_me_enabled() -> bool:
    try:
        data = _read_secure_data()
        # Existing installs had no preference flag. Preserve their current
        # checked-by-default behavior until the user changes the setting.
        return bool(data.get("remember_me_enabled", True))
    except Exception:
        return True


def save_remember_me_enabled(enabled: bool) -> bool:
    try:
        data = _read_secure_data()
        data["remember_me_enabled"] = bool(enabled)
        if not enabled:
            data.pop("remember_me", None)
            data.pop("momo", None)
            data.pop("first_name", None)
            data.pop("pin", None)
        return _write_secure_data(data) is True
    except Exception:
        return False


def _is_valid_biometric_pin_blob(value: str) -> bool:
    if not 32 <= len(value) <= 8192 or not re.fullmatch(r"[A-Za-z0-9+/]+={0,2}", value):
        return False
    try:
        envelope = base64.b64decode(value, validate=True)
        return len(envelope) >= 29 and envelope[0] == 12
    except Exception:
        return False


def save_biometric_pin_blob(blob: str) -> bool:
    """Persist only an Android Keystore AES-GCM envelope, never a raw PIN."""
    value = str(blob or "").strip()
    if not _is_valid_biometric_pin_blob(value):
        return False
    try:
        data = _read_secure_data()
        data["biometric_pin_blob"] = value
        return _write_secure_data(data) is True
    except Exception:
        return False


def get_biometric_pin_blob() -> str:
    try:
        value = str(_read_secure_data().get("biometric_pin_blob", "") or "").strip()
        return value if _is_valid_biometric_pin_blob(value) else ""
    except Exception:
        return ""


def clear_biometric_pin_blob() -> bool:
    try:
        data = _read_secure_data()
        data.pop("biometric_pin_blob", None)
        return _write_secure_data(data) is True
    except Exception:
        return False


def get_biometric_setup_prompted() -> bool:
    """Return whether the one-time post-login biometric offer was already shown."""
    try:
        return bool(_read_secure_data().get("biometric_setup_prompted", False))
    except Exception:
        return False


def save_biometric_setup_prompted(prompted: bool = True) -> bool:
    """Persist the one-time biometric offer decision in encrypted local storage."""
    try:
        data = _read_secure_data()
        data["biometric_setup_prompted"] = bool(prompted)
        return _write_secure_data(data) is True
    except Exception:
        return False


def save_privacy_mode(enabled: bool):
    try:
        data = _read_secure_data()
        data["privacy_mode"] = bool(enabled)
        _write_secure_data(data)
    except Exception:
        pass


def get_privacy_mode() -> bool:
    data = _read_secure_data()
    return bool(data.get("privacy_mode", True))


def save_last_app_update_notice(release_key: str) -> None:
    """Persist update reminder timing in the encrypted local session store."""
    try:
        data = _read_secure_data()
        data["last_app_update_notice"] = str(release_key or "").strip()[:80]
        data["last_app_update_notice_at"] = time.time()
        _write_secure_data(data)
    except Exception:
        pass


def get_last_app_update_notice() -> str:
    try:
        data = _read_secure_data()
        key = str(data.get("last_app_update_notice", "") or "").strip()
        shown_at = float(data.get("last_app_update_notice_at", 0) or 0)
        # If the user chooses Later, remind them again the next day while this
        # release is still current. A newer release is shown immediately.
        if time.time() - shown_at >= 24 * 60 * 60:
            return ""
        return key
    except Exception:
        return ""


def save_loan_terms_acceptance(user_key: str, version: str) -> None:
    """Persist a versioned loan terms acceptance without storing account identifiers."""
    normalized_user = str(user_key or "").strip().lower()
    normalized_version = str(version or "").strip()
    if not normalized_user or not normalized_version:
        return
    try:
        data = _read_secure_data()
        acceptances = data.get("loan_terms_acceptance")
        if not isinstance(acceptances, dict):
            acceptances = {}
        user_hash = hashlib.sha256(normalized_user.encode("utf-8")).hexdigest()
        acceptances[user_hash] = {
            "version": normalized_version,
            "accepted_at": time.time(),
        }
        data["loan_terms_acceptance"] = acceptances
        _write_secure_data(data)
    except Exception:
        return


def get_loan_terms_acceptance(user_key: str) -> str:
    normalized_user = str(user_key or "").strip().lower()
    if not normalized_user:
        return ""
    try:
        data = _read_secure_data()
        acceptances = data.get("loan_terms_acceptance")
        if not isinstance(acceptances, dict):
            return ""
        user_hash = hashlib.sha256(normalized_user.encode("utf-8")).hexdigest()
        value = acceptances.get(user_hash)
        if isinstance(value, dict):
            return str(value.get("version") or "").strip()
        return str(value or "").strip()
    except Exception:
        return ""


def _decode_jwt_payload(token: str) -> dict:
    try:
        payload_part = str(token or "").split(".")[1]
        padded = payload_part + ("=" * (-len(payload_part) % 4))
        decoded = base64.urlsafe_b64decode(padded.encode("ascii"))
        payload = json.loads(decoded.decode("utf-8"))
        return payload if isinstance(payload, dict) else {}
    except Exception:
        return {}


def token_is_expired(token: str) -> bool:
    payload = _decode_jwt_payload(token)
    exp = payload.get("exp")
    if exp in {None, ""}:
        return False
    try:
        return float(exp) <= (time.time() + TOKEN_EXPIRY_SKEW_SECONDS)
    except Exception:
        return False


def get_token() -> str:
    try:
        data = _read_secure_data()
        token = str(data.get("access_token", "") or "").strip()
        if token and token_is_expired(token):
            clear_token()
            return ""
        return token
    except Exception:
        return ""
    return ""


def save_app_run_marker(value: bool) -> None:
    try:
        data = _read_secure_data()
        data["app_run_marker"] = bool(value)
        _write_secure_data(data)
    except Exception:
        return


def get_app_run_marker() -> bool:
    try:
        return bool(_read_secure_data().get("app_run_marker", False))
    except Exception:
        return False


def save_app_backgrounded_at(value) -> None:
    try:
        data = _read_secure_data()
        if value in {None, ""}:
            data.pop("app_backgrounded_at", None)
        else:
            data["app_backgrounded_at"] = float(value)
        _write_secure_data(data)
    except Exception:
        return


def get_app_backgrounded_at():
    try:
        value = _read_secure_data().get("app_backgrounded_at")
        return None if value in {None, ""} else float(value)
    except (TypeError, ValueError, OverflowError):
        return None


def save_force_login_next_start(value: bool) -> None:
    try:
        data = _read_secure_data()
        data["force_login_next_start"] = bool(value)
        _write_secure_data(data)
    except Exception:
        return


def get_force_login_next_start() -> bool:
    try:
        return bool(_read_secure_data().get("force_login_next_start", False))
    except Exception:
        return False


# Serialize encrypted session reads and read-modify-write updates. The RLock
# allows helpers to call other helpers without deadlocking.
def _synchronized_storage(function):
    @wraps(function)
    def _wrapped(*args, **kwargs):
        with _STORAGE_LOCK:
            return function(*args, **kwargs)
    return _wrapped


for _storage_function_name in (
    "_read_secure_data", "_write_secure_data", "_atomic_write",
    "save_token", "clear_token", "save_refresh_token", "get_refresh_token",
    "clear_refresh_token", "save_user", "get_user", "clear_user",
    "save_session_expiry", "get_session_expiry", "clear_session_expiry",
    "save_remember_me", "get_remember_me", "clear_remember_me",
    "get_remember_me_enabled", "save_remember_me_enabled",
    "save_biometric_pin_blob", "get_biometric_pin_blob",
    "clear_biometric_pin_blob",
    "save_privacy_mode", "get_privacy_mode", "save_last_app_update_notice",
    "get_last_app_update_notice", "save_loan_terms_acceptance",
    "get_loan_terms_acceptance", "get_token", "save_app_run_marker",
    "get_app_run_marker", "save_app_backgrounded_at",
    "get_app_backgrounded_at", "save_force_login_next_start",
    "get_force_login_next_start", "clear_auth_data",
):
    globals()[_storage_function_name] = _synchronized_storage(
        globals()[_storage_function_name]
    )
