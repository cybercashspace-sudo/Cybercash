from __future__ import annotations

import json
import logging
import re
from pathlib import Path
from threading import Thread

from kivy.clock import Clock
from kivy.lang import Builder
from kivy.properties import BooleanProperty, ColorProperty, StringProperty
from kivy.uix.behaviors import ButtonBehavior
from kivy.uix.boxlayout import BoxLayout
from kivymd.app import MDApp
from core.message_sanitizer import extract_backend_message
from core.navigation import navigate
from core.session import session
from components.app_snackbar import show_app_snackbar
from core.popup_manager import show_confirm_dialog, show_message_dialog
from features.auth.auth_controller import AuthController
from core.responsive_screen import ResponsiveScreen
from utils.network import normalize_ghana_number

logger = logging.getLogger("cybercash.app")


class FingerprintLoginButton(ButtonBehavior, BoxLayout):
    """One touch target covering the fingerprint icon, label, and full row."""


class LoginScreen(ResponsiveScreen):
    # Keep auth navigation responsive while network sign-in is pending. The
    # sign-in button itself remains disabled to prevent duplicate requests.
    block_interaction_while_loading = False

    password_visible = BooleanProperty(False)
    loading = BooleanProperty(False)
    remember_me = BooleanProperty(True)
    fingerprint_enabled = BooleanProperty(False)
    feedback_text = StringProperty("")
    feedback_color = ColorProperty((0.74, 0.76, 0.80, 1))

    def __init__(self, **kwargs):
        super().__init__(**kwargs)
        self.controller = AuthController()
        self._login_generation = 0
        self._login_inflight = False
        self._active = False
        self._syncing_momo_input = False
        self._syncing_remember_toggle = False
        self._fingerprint_inflight = False
        self._navigation_retry_event = None
        self._navigation_retry_target = ""
        self._navigation_retry_attempts = 0

    def on_leave(self, *_args):
        self._active = False
        self._login_generation += 1
        self._fingerprint_inflight = False
        self._pending_fingerprint = None
        if self._navigation_retry_event is not None:
            self._navigation_retry_event.cancel()
            self._navigation_retry_event = None
        self._navigation_retry_target = ""
        self._navigation_retry_attempts = 0
        self._set_loading(False)
        self._set_text("", "pin_input")
        parent_on_leave = getattr(super(), "on_leave", None)
        if callable(parent_on_leave):
            return parent_on_leave(*_args)

    def on_pre_enter(self, *_args):
        self._active = True
        self._login_generation += 1
        self.password_visible = False
        self._set_text("", "momo_input", "pin_input")
        self._restore_remembered_identity()
        self._refresh_fingerprint_state()
        pin_input = self.ids.get("pin_input")
        if pin_input is not None and hasattr(pin_input, "password"):
            pin_input.password = True
        if pin_input is not None and hasattr(pin_input, "password_visible"):
            pin_input.password_visible = False
        self._set_loading(self._login_inflight)
        self._sync_auth_controls()

    def on_enter(self):
        self.start_animation()

    def start_animation(self, *_args):
        return

    def _get_text(self, *names: str) -> str:
        for name in names:
            widget = self.ids.get(name)
            if widget is None:
                continue
            value = getattr(widget, "text", "")
            if value is not None:
                return str(value).strip()
        return ""

    def _set_text(self, value: str, *names: str) -> None:
        for name in names:
            widget = self.ids.get(name)
            if widget is None or not hasattr(widget, "text"):
                continue
            widget.text = str(value or "")

    def _restore_remembered_identity(self) -> None:
        self._set_text("", "momo_input")
        try:
            remember_enabled = bool(session.get_remember_me_enabled())
        except Exception:
            remember_enabled = True
        self.remember_me = remember_enabled
        if not remember_enabled:
            logger.debug("Remember Me is disabled; no phone number was restored.")
            return

        try:
            remembered = session.get_remember_me() or {}
        except Exception:
            remembered = {}

        momo_number = str(remembered.get("momo") or "").strip()
        if not momo_number:
            logger.debug("Remember Me has no saved phone number to restore.")
            return

        self.remember_me = True
        self._set_text(momo_number, "momo_input")
        logger.info("Remember Me phone number restored from secure storage.")

    def _sync_auth_controls(self) -> None:
        password_toggle = self.ids.get("password_toggle")
        if password_toggle is not None:
            if hasattr(password_toggle, "visible"):
                password_toggle.visible = self.password_visible
            elif hasattr(password_toggle, "icon"):
                password_toggle.icon = "eye" if self.password_visible else "eye-off"

        password_field = self.ids.get("pin_input")
        if password_field is not None:
            if hasattr(password_field, "password_visible"):
                password_field.password_visible = self.password_visible
            if hasattr(password_field, "password"):
                password_field.password = not self.password_visible

        remember_toggle = self.ids.get("remember_toggle")
        if remember_toggle is None:
            remember_toggle = self.ids.get("remember_me_toggle")
        if remember_toggle is not None:
            self._syncing_remember_toggle = True
            try:
                if hasattr(remember_toggle, "checked"):
                    remember_toggle.checked = self.remember_me
                elif hasattr(remember_toggle, "active"):
                    remember_toggle.active = self.remember_me
            finally:
                self._syncing_remember_toggle = False

    def toggle_password(self):
        self.password_visible = not self.password_visible
        pin_field = self.ids.get("pin_input")
        if pin_field is not None:
            if hasattr(pin_field, "password_visible"):
                pin_field.password_visible = self.password_visible
            pin_field.password = not self.password_visible
        self._sync_auth_controls()

    def on_momo_input(self, text: str) -> None:
        if self._syncing_momo_input:
            return

        raw = str(text or "").strip()
        normalized = normalize_ghana_number(raw)
        field = self.ids.get("momo_input")
        if field is None or not normalized or normalized == raw:
            return
        try:
            self._syncing_momo_input = True
            field.text = normalized
        finally:
            self._syncing_momo_input = False

    def submit(self):
        self.login()

    def toggle_remember(self, *args):
        if getattr(self, "_syncing_remember_toggle", False):
            return
        active = False
        for value in reversed(args):
            if isinstance(value, bool):
                active = value
                break
            if hasattr(value, "active"):
                active = bool(getattr(value, "active"))
                break
        self.remember_me = bool(active)
        try:
            persisted = session.set_remember_me_enabled(self.remember_me) is True
        except Exception:
            persisted = False
        if not persisted:
            logger.warning("Remember Me preference could not be saved to secure storage.")
            try:
                self.remember_me = bool(session.get_remember_me_enabled())
            except Exception:
                self.remember_me = True
            self._sync_auth_controls()
            show_message = getattr(self, "show_message", None)
            if callable(show_message):
                show_message("Could not save this setting securely. Please try again.")
            return
        if not self.remember_me:
            logger.info("Remember Me was disabled and the saved phone number was cleared.")
        else:
            logger.info("Remember Me was enabled.")
        self._sync_auth_controls()

    def login(self):
        if self._login_inflight:
            return

        momo_number = self._get_text("momo_input")
        pin = self._get_text("pin_input")

        if momo_number == "":
            self.show_message("Please enter your MoMo number.")
            return

        if pin == "":
            self.show_message("Please enter your PIN.")
            return

        self._set_loading(True)
        self._login_inflight = True
        generation = self._login_generation
        worker = Thread(
            target=self._login_worker,
            args=(momo_number, pin, generation, True),
            daemon=True,
        )
        try:
            worker.start()
        except Exception:
            # On memory-constrained devices thread creation can fail. Restore
            # the controls immediately instead of leaving sign-in locked.
            self._login_inflight = False
            self._set_loading(False)
            self.show_message("Sign-in is temporarily unavailable. Please try again.")

    def _set_loading(self, value: bool) -> None:
        self.loading = bool(value)
        button = self.ids.get("login_button")
        if button is not None:
            if hasattr(button, "loading"):
                button.loading = bool(value)
            else:
                button.disabled = bool(value)
        fingerprint_button = self.ids.get("fingerprint_button")
        if fingerprint_button is not None:
            fingerprint_button.disabled = bool(value) or not self.fingerprint_enabled

    def _refresh_fingerprint_state(self) -> None:
        try:
            from core.biometric import fingerprint_credential_available
            sealed_blob = session.get_biometric_pin_blob()
            self.fingerprint_enabled = bool(
                sealed_blob and fingerprint_credential_available(sealed_blob)
            )
        except Exception:
            self.fingerprint_enabled = False
        self._set_loading(self._login_inflight or self._fingerprint_inflight)

    def login_with_fingerprint(self) -> None:
        if self._login_inflight or self._fingerprint_inflight:
            return
        sealed_blob = session.get_biometric_pin_blob()
        if not sealed_blob:
            self.fingerprint_enabled = False
            self.show_message("Fingerprint sign-in is not set up. Sign in with your PIN and enable it in Settings.")
            return
        try:
            from core.biometric import decrypt_payload, fingerprint_available, fingerprint_credential_available
            if not fingerprint_available():
                self.fingerprint_enabled = False
                self._sync_auth_controls()
                self.show_message("Fingerprint is unavailable. Sign in with your PIN and check your device settings.")
                return
            if not fingerprint_credential_available(sealed_blob):
                self.fingerprint_enabled = False
                self._sync_auth_controls()
                self.show_message("Fingerprint sign-in needs to be set up again. Sign in with your PIN and enable it in Settings.")
                return
        except Exception:
            self.fingerprint_enabled = False
            self._sync_auth_controls()
            self.show_message("Fingerprint sign-in is unavailable on this device.")
            return

        self._fingerprint_inflight = True
        self._set_loading(True)
        generation = self._login_generation
        started = decrypt_payload(
            sealed_blob,
            lambda status, decrypted: Clock.schedule_once(
                lambda _dt, result=status, value=decrypted, gen=generation:
                self._finish_fingerprint_unlock(result, value, gen)
            ),
        )
        if not started:
            self._fingerprint_inflight = False
            self._set_loading(False)
            self.show_message("Fingerprint prompt could not open. Please try again.")

    def _finish_fingerprint_unlock(self, status: str, decrypted: str, generation: int) -> None:
        self._fingerprint_inflight = False
        if not self._active or generation != self._login_generation:
            self._set_loading(self._login_inflight)
            return
        if status != "success":
            self._set_loading(False)
            if status in {"key_invalid", "corrupt"}:
                session.clear_biometric_pin_blob()
                from core.biometric import delete_local_key
                delete_local_key()
                self.fingerprint_enabled = False
                self.show_message("Fingerprint setup changed. Sign in with your PIN and enable fingerprint sign-in again.")
            elif status != "cancelled":
                self.show_message("Fingerprint could not be verified. Please try again or sign in with your PIN.")
            return

        try:
            credentials = json.loads(decrypted)
            momo_number = normalize_ghana_number(
                str(credentials.get("momo_number") or "")
            )
            pin = str(credentials.get("pin") or "")
            if not re.fullmatch(r"0[0-9]{9}", momo_number) or not re.fullmatch(r"[0-9]{4}", pin):
                raise ValueError("invalid biometric credential")
        except Exception:
            session.clear_biometric_pin_blob()
            from core.biometric import delete_local_key
            delete_local_key()
            self.fingerprint_enabled = False
            self._set_loading(False)
            self.show_message("Fingerprint setup needs to be repeated. Sign in with your PIN and enable it again.")
            return
        finally:
            # Drop the decrypted bundle as soon as its short-lived values are extracted.
            decrypted = ""

        self._login_inflight = True
        self._set_loading(True)
        worker = Thread(
            target=self._login_worker,
            args=(momo_number, pin, generation, False),
            daemon=True,
            name="cybercash-fingerprint-login",
        )
        try:
            worker.start()
        except Exception:
            self._login_inflight = False
            pin = ""
            self._set_loading(False)
            self.show_message("Sign-in is temporarily unavailable. Please try again.")

    def _login_worker(
        self,
        momo_number: str,
        pin: str,
        generation: int,
        offer_fingerprint_setup: bool = False,
    ) -> None:
        try:
            result = self.controller.login(momo_number, pin, defer_apply=True)
        except Exception as exc:
            message = extract_backend_message(
                exc,
                fallback="Login failed. Please try again.",
            )
            Clock.schedule_once(lambda _dt, msg=message, gen=generation: self._finish_login_failure(msg, gen))
            return

        saved_pin = ""
        if (
            offer_fingerprint_setup
            and isinstance(result, dict)
            and str(result.get("access_token", "") or "").strip()
        ):
            saved_pin = str(pin or "")
        Clock.schedule_once(
            lambda _dt, res=result, momo=momo_number, gen=generation,
            offer=bool(offer_fingerprint_setup), pin_value=saved_pin:
            self._apply_login_response(
                momo,
                res,
                gen,
                pin_value,
                offer,
            )
        )

    def _finish_login_failure(self, message: str, generation: int | None = None) -> None:
        self._login_inflight = False
        # A stale callback must also release the spinner. The screen may have
        # been left and re-entered while the worker was still in flight.
        self._set_loading(False)
        if not self._active or generation != self._login_generation:
            return
        self._show_login_error(message)

    def _show_login_error(self, payload, fallback: str = "Unable to sign in right now.") -> None:
        message = extract_backend_message(payload, fallback=fallback)
        title = "Incorrect PIN" if message.startswith("Incorrect PIN.") else "Sign-in failed"
        show_message_dialog(self, title=title, message=message, close_label="Close")

    def _apply_login_response(
        self,
        momo_number: str,
        result: dict,
        generation: int | None = None,
        pin: str = "",
        offer_fingerprint_setup: bool = False,
    ) -> None:
        self._login_inflight = False
        # Clear the loading popup even when this response belongs to an older
        # screen visit and should no longer update the UI.
        self._set_loading(False)
        if not self._active or generation != self._login_generation:
            return
        try:
            if not isinstance(result, dict):
                self._show_login_error(result)
                return

            status = str(result.get("status", "") or "").strip().lower()

            if status in {"verify_required", "verification_required", "registered"}:
                app = MDApp.get_running_app()
                if app is not None:
                    app.pending_momo = momo_number
                self.show_message("Verify your account to continue.")
                self._go_to_screen("otp", fallback="login")
                return

            if status == "pending_kyc":
                self.show_message("Your agent onboarding is pending KYC approval.")
                return

            token = str(result.get("access_token", "") or "").strip()
            if token:
                self.controller.apply_login_result(result, momo_number=momo_number, prepared=True)
                if self.remember_me:
                    self._save_remember_me(momo_number, result)
                app = MDApp.get_running_app()
                target_screen = "home"
                if app is not None:
                    get_target = getattr(app, "get_authenticated_target", None)
                    if callable(get_target):
                        target_screen = str(get_target() or "home")
                    elif bool(getattr(app, "is_admin", False)):
                        target_screen = "admin_dashboard"
                    elif bool(getattr(app, "is_agent_active", False)):
                        target_screen = "agent_dashboard"
                if offer_fingerprint_setup and pin and self._can_offer_fingerprint_setup():
                    self._offer_fingerprint_setup(
                        momo_number,
                        pin,
                        target_screen,
                        generation,
                    )
                else:
                    self.show_message("Welcome back! You are signed in.")
                    self._finish_authenticated_navigation(target_screen)
                return

            self._show_login_error(result)
        except Exception:
            self._show_login_error("Login failed. Please try again.", fallback="Login failed. Please try again.")
        finally:
            pin = ""
            self._set_loading(False)

    def _can_offer_fingerprint_setup(self) -> bool:
        try:
            if session.get_biometric_pin_blob():
                self.fingerprint_enabled = True
                if not session.get_biometric_setup_prompted():
                    session.set_biometric_setup_prompted(True)
                return False
            if session.get_biometric_setup_prompted():
                return False
            from core.biometric import fingerprint_available
            return bool(fingerprint_available())
        except Exception:
            return False

    def _offer_fingerprint_setup(
        self,
        momo_number: str,
        pin: str,
        target_screen: str,
        generation: int | None,
    ) -> None:
        # Save this decision before showing Android's biometric prompt so the
        # app asks only once, including after force-close and app upgrades.
        if not session.set_biometric_setup_prompted(True):
            self.show_message("Fingerprint setup is unavailable. You are signed in.")
            self._finish_authenticated_navigation(target_screen)
            return
        pin_holder = {"value": str(pin or "")}

        def _enable() -> None:
            pin_for_enrollment = pin_holder.pop("value", "")
            self._begin_post_login_fingerprint_enrollment(
                momo_number,
                pin_for_enrollment,
                target_screen,
                generation,
            )

        def _skip() -> None:
            pin_holder.clear()
            self.show_message("Welcome back! You are signed in.")
            self._finish_authenticated_navigation(target_screen)

        show_confirm_dialog(
            self,
            title="Enable Fingerprint Sign-In",
            message="Use your device fingerprint to sign in faster next time? Your PIN will be encrypted on this device and will only be available after fingerprint verification.",
            on_confirm=_enable,
            confirm_label="Enable",
            cancel_label="Not now",
            on_cancel=_skip,
        )

    def _begin_post_login_fingerprint_enrollment(
        self,
        momo_number: str,
        pin: str,
        target_screen: str,
        generation: int | None,
    ) -> None:
        try:
            from core.biometric import encrypt_payload, fingerprint_available
            if not fingerprint_available():
                self.show_message("Fingerprint is unavailable. You are signed in.")
                self._finish_authenticated_navigation(target_screen)
                return
            payload = json.dumps(
                {"momo_number": momo_number, "pin": pin},
                separators=(",", ":"),
            )
            started = encrypt_payload(
                payload,
                lambda status, sealed: Clock.schedule_once(
                    lambda _dt, state=status, blob=sealed, target=target_screen, gen=generation:
                    self._finish_post_login_fingerprint_enrollment(state, blob, target, gen)
                ),
            )
            payload = ""
            pin = ""
            if not started:
                self.show_message("Fingerprint setup could not start. You are signed in.")
                self._finish_authenticated_navigation(target_screen)
        except Exception:
            logger.exception("Post-login fingerprint enrollment could not start.")
            self.show_message("Fingerprint setup is unavailable. You are signed in.")
            self._finish_authenticated_navigation(target_screen)

    def _finish_post_login_fingerprint_enrollment(
        self,
        status: str,
        sealed_blob: str,
        target_screen: str,
        generation: int | None,
    ) -> None:
        if not self._active or generation != self._login_generation:
            return
        if status == "success" and session.set_biometric_pin_blob(sealed_blob):
            self.fingerprint_enabled = True
            self.show_message("Fingerprint sign-in is ready.")
        else:
            if status == "success":
                session.clear_biometric_pin_blob()
                try:
                    from core.biometric import delete_local_key
                    delete_local_key()
                except Exception:
                    pass
                message = "Secure fingerprint setup could not be saved. You are signed in."
            elif status == "cancelled":
                message = "Fingerprint setup was cancelled. You are signed in."
            else:
                message = "Fingerprint setup could not be completed. You are signed in."
            self.show_message(message)
        self._finish_authenticated_navigation(target_screen)

    def _finish_authenticated_navigation(self, target_screen: str) -> None:
        if not self._go_to_screen(target_screen, fallback=""):
            self._schedule_authenticated_navigation(target_screen)

    def _save_remember_me(self, momo_number: str, result: dict) -> None:
        first_name = ""
        if isinstance(result, dict):
            user = result.get("user")
            if isinstance(user, dict):
                first_name = str(
                    user.get("first_name")
                    or user.get("name")
                    or user.get("full_name")
                    or ""
                ).strip()
            if not first_name:
                first_name = str(result.get("first_name") or "").strip()

        try:
            if session.set_remember_me(
                momo_number,
                first_name=first_name,
            ) is True:
                logger.info("Remember Me phone number saved to secure storage.")
            else:
                logger.warning("Remember Me phone number could not be saved to secure storage.")
        except Exception:
            logger.warning("Remember Me phone number save failed in secure storage.")

    def _go_to_screen(self, screen_name: str, fallback: str = "login") -> bool:
        app = MDApp.get_running_app()
        if app is not None and hasattr(app, "go_to_screen"):
            return bool(app.go_to_screen(screen_name, fallback=fallback))

        if self.manager is not None and self.manager.has_screen(screen_name):
            return navigate(self.manager, screen_name, fallback=fallback, transition_style="fade")

        return False

    def _schedule_authenticated_navigation(self, target: str) -> None:
        self._navigation_retry_target = str(target or "home").strip() or "home"
        if self._navigation_retry_event is None and self._active:
            self._navigation_retry_event = Clock.schedule_once(self._retry_authenticated_navigation, 0.18)

    def _retry_authenticated_navigation(self, _dt) -> None:
        self._navigation_retry_event = None
        target = self._navigation_retry_target
        if not self._active or not target:
            return
        if self._go_to_screen(target, fallback=""):
            self._navigation_retry_target = ""
            self._navigation_retry_attempts = 0
            return

        self._navigation_retry_attempts += 1
        if self._navigation_retry_attempts < 8:
            self._navigation_retry_event = Clock.schedule_once(self._retry_authenticated_navigation, 0.18)
            return

        self._navigation_retry_target = ""
        self._navigation_retry_attempts = 0
        self.show_message("You are signed in, but the dashboard did not open. Please tap Sign In to continue.")

    def forgot_password(self):
        if self._go_to_screen("reset_pin", fallback="login"):
            return
        self.show_message("Forgot Password")

    def forgot_pin(self):
        self.forgot_password()

    def signup(self):
        if self._go_to_screen("register", fallback="login"):
            return
        self.show_message("Navigate to Sign Up")

    def google_login(self):
        self.show_message("Google sign-in is not available yet.")

    def facebook_login(self):
        self.show_message("Facebook sign-in is not available yet.")

    def apple_login(self):
        self.show_message("Apple sign-in is not available yet.")

    def phone_login(self):
        momo_number = self._get_text("momo_input")
        pin = self._get_text("pin_input")

        if momo_number and pin:
            self.login()
            return

        target_id = "momo_input" if not momo_number else "pin_input"
        target = self.ids.get(target_id)
        if target is not None and hasattr(target, "focus"):
            target.focus = True

        self.show_message("Use your MoMo number and PIN.")

    def show_message(self, text):
        show_app_snackbar(text)


_LOGIN_KV = str(Path(__file__).with_name("login.kv"))
_LOADED_KV_FILES = list(getattr(Builder, "files", []) or [])
if _LOGIN_KV not in _LOADED_KV_FILES:
    Builder.load_file(_LOGIN_KV)
