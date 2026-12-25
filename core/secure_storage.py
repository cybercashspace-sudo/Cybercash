from __future__ import annotations

"""Storage abstraction for auth/session data.

This currently delegates to the existing local persistence helpers so the app
keeps working in development builds. The interface is isolated here so Android
secure storage can replace the internals later without changing the rest of the
app.
"""

from storage import (
    clear_remember_me,
    clear_refresh_token,
    clear_auth_data,
    clear_session_expiry,
    clear_user,
    clear_token,
    get_privacy_mode,
    get_remember_me,
    get_remember_me_enabled,
    get_refresh_token,
    get_session_expiry,
    get_user,
    get_token,
    save_privacy_mode,
    save_remember_me,
    save_remember_me_enabled,
    save_biometric_pin_blob,
    get_biometric_pin_blob,
    clear_biometric_pin_blob,
    get_biometric_setup_prompted,
    save_biometric_setup_prompted,
    save_refresh_token,
    save_session_expiry,
    save_user,
    save_token,
)


class SecureStorage:
    def save_token(self, token: str) -> None:
        save_token(token)

    def get_token(self) -> str:
        return str(get_token() or "").strip()

    def clear_token(self) -> None:
        clear_token()

    def clear_auth_data(self) -> bool:
        return clear_auth_data() is True

    def save_refresh_token(self, refresh_token: str) -> None:
        save_refresh_token(refresh_token)

    def get_refresh_token(self) -> str:
        return str(get_refresh_token() or "").strip()

    def clear_refresh_token(self) -> None:
        clear_refresh_token()

    def save_user(self, user: dict | None) -> None:
        save_user(user)

    def get_user(self) -> dict:
        user = get_user()
        return user if isinstance(user, dict) else {}

    def clear_user(self) -> None:
        clear_user()

    def save_session_expiry(self, expires_at) -> None:
        save_session_expiry(expires_at)

    def get_session_expiry(self):
        return get_session_expiry()

    def clear_session_expiry(self) -> None:
        clear_session_expiry()

    def save_remember_me(self, momo: str, first_name: str = "") -> bool:
        return save_remember_me(momo, first_name=first_name)

    def get_remember_me(self) -> dict | None:
        return get_remember_me()

    def clear_remember_me(self) -> bool:
        return clear_remember_me()

    def get_remember_me_enabled(self) -> bool:
        return bool(get_remember_me_enabled())

    def save_remember_me_enabled(self, enabled: bool) -> bool:
        return save_remember_me_enabled(bool(enabled)) is True

    def save_biometric_pin_blob(self, blob: str) -> bool:
        return save_biometric_pin_blob(blob) is True

    def get_biometric_pin_blob(self) -> str:
        return str(get_biometric_pin_blob() or "")

    def clear_biometric_pin_blob(self) -> bool:
        return clear_biometric_pin_blob() is True

    def get_biometric_setup_prompted(self) -> bool:
        return get_biometric_setup_prompted() is True

    def save_biometric_setup_prompted(self, prompted: bool = True) -> bool:
        return save_biometric_setup_prompted(bool(prompted)) is True

    def save_privacy_mode(self, enabled: bool) -> None:
        save_privacy_mode(bool(enabled))

    def get_privacy_mode(self) -> bool:
        return bool(get_privacy_mode())

    def clear(self) -> None:
        clear_token()
        clear_refresh_token()
        clear_user()
        clear_session_expiry()
        clear_remember_me()
        clear_biometric_pin_blob()

