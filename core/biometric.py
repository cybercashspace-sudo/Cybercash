from __future__ import annotations

"""Android Keystore backed, fingerprint-gated PIN credential storage."""

from typing import Callable

from kivy.utils import platform

_callbacks = []


def _bridge():
    if str(platform or "").lower() != "android":
        return None
    from jnius import autoclass
    return autoclass("org.cybercash.security.CyberCashFingerprintBridge")


def fingerprint_available() -> bool:
    try:
        bridge = _bridge()
        return bool(bridge and bridge.isAvailable())
    except Exception:
        return False


def fingerprint_credential_available(sealed_payload: str) -> bool:
    """Return true only when this install has an enrolled biometric and usable vault key."""
    try:
        bridge = _bridge()
        value = str(sealed_payload or "").strip()
        return bool(bridge and value and bridge.isCredentialAvailable(value))
    except Exception:
        return False


def delete_local_key() -> bool:
    try:
        bridge = _bridge()
        if bridge is None:
            return False
        return bool(bridge.deleteKey())
    except Exception:
        return False


def _run(operation: str, value: str, callback: Callable[[str, str], None]) -> bool:
    try:
        from jnius import PythonJavaClass, autoclass, java_method

        class _Callback(PythonJavaClass):
            __javainterfaces__ = [
                "org/cybercash/security/CyberCashFingerprintBridge$ResultCallback"
            ]
            __javacontext__ = "app"

            def __init__(self, on_result):
                super().__init__()
                self._on_result = on_result

            @java_method("(Ljava/lang/String;Ljava/lang/String;)V")
            def onResult(self, status, result):
                try:
                    self._on_result(str(status or "failed"), str(result or ""))
                finally:
                    try:
                        _callbacks.remove(self)
                    except ValueError:
                        pass

        bridge = _bridge()
        if bridge is None or not fingerprint_available():
            return False
        proxy = _Callback(callback)
        _callbacks.append(proxy)
        if operation == "encrypt":
            bridge.encryptPayload(str(value), proxy)
        else:
            bridge.decryptPayload(str(value), proxy)
        return True
    except Exception:
        return False


def encrypt_payload(payload: str, callback: Callable[[str, str], None]) -> bool:
    return _run("encrypt", payload, callback)


def decrypt_payload(sealed: str, callback: Callable[[str, str], None]) -> bool:
    return _run("decrypt", sealed, callback)
