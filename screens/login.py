from __future__ import annotations

from pathlib import Path
from threading import Thread

from kivy.clock import Clock
from kivy.lang import Builder
from kivy.properties import BooleanProperty, ColorProperty, StringProperty
from kivymd.app import MDApp
from core.message_sanitizer import extract_backend_message
from core.navigation import navigate
from core.session import session
from components.app_snackbar import show_app_snackbar
from core.popup_manager import show_message_dialog
from features.auth.auth_controller import AuthController
from core.responsive_screen import ResponsiveScreen
from utils.network import normalize_ghana_number


class LoginScreen(ResponsiveScreen):
    # Keep auth navigation responsive while network sign-in is pending. The
    # sign-in button itself remains disabled to prevent duplicate requests.
    block_interaction_while_loading = False

    password_visible = BooleanProperty(False)
    loading = BooleanProperty(False)
    remember_me = BooleanProperty(True)
    feedback_text = StringProperty("")
    feedback_color = ColorProperty((0.74, 0.76, 0.80, 1))

    def __init__(self, **kwargs):
        # Initialize these before Kivy builds the KV rules, because checkbox
        # and input bindings may fire during widget construction.
        self._remember_save_event = None
        self._remember_pending_phone = ""
        # KV may dispatch checkbox's initial on_active event while widgets
        # are being constructed. Ignore it until the persisted preference has
        # been restored, otherwise a saved opt-out can be overwritten by the
        # checkbox's default state.
        self._remember_controls_ready = False
        super().__init__(**kwargs)
        self.controller = AuthController()
        self._login_generation = 0
        self._login_inflight = False
        self._active = False
        self._syncing_momo_input = False
        self._navigation_retry_event = None
        self._navigation_retry_target = ""
        self._navigation_retry_attempts = 0

    def on_leave(self, *_args):
        self._active = False
        self._login_generation += 1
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
        pin_input = self.ids.get("pin_input")
        if pin_input is not None and hasattr(pin_input, "password"):
            pin_input.password = True
        if pin_input is not None and hasattr(pin_input, "password_visible"):
            pin_input.password_visible = False
        self._set_loading(self._login_inflight)
        self._sync_auth_controls()
        self._remember_controls_ready = True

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
        try:
            self.remember_me = session.get_remember_me_enabled()
            remembered = session.get_remember_me() or {}
        except Exception:
            # If secure storage cannot be read, do not opt the user into
            # remembering new input without an explicit successful write.
            self.remember_me = False
            remembered = {}
        self._remember_persisted_enabled = bool(self.remember_me)

        if not self.remember_me:
            self._set_text("", "momo_input")
            return

        momo_number = str(remembered.get("momo") or "").strip()
        if not momo_number:
            return

        self.remember_me = True
        self._set_text(momo_number, "momo_input")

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
            if hasattr(remember_toggle, "checked"):
                remember_toggle.checked = self.remember_me
            elif hasattr(remember_toggle, "active"):
                remember_toggle.active = self.remember_me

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
        if field is not None and normalized and normalized != raw:
            try:
                self._syncing_momo_input = True
                field.text = normalized
            finally:
                self._syncing_momo_input = False

        # Remember the phone as the user enters it, not only after a
        # successful sign-in. This keeps the number available after a failed
        # attempt or app restart while never persisting the PIN field.
        self._persist_remembered_phone(normalized or raw)

    def _persist_remembered_phone(self, momo_number: str) -> None:
        if not self.remember_me:
            return
        normalized = normalize_ghana_number(str(momo_number or "").strip())
        digits = "".join(character for character in normalized if character.isdigit())
        # Keep the last complete Ghanaian number while the user edits the
        # field. Partial or invalid input must never overwrite the saved value.
        if len(digits) != 10 or not normalized.startswith("0"):
            return
        self._remember_pending_phone = normalized
        remember_event = getattr(self, "_remember_save_event", None)
        if remember_event is not None:
            remember_event.cancel()
            self._remember_save_event = None
        # Save complete values immediately so a force-close cannot lose them.
        self._save_remembered_phone(0)

    def _save_remembered_phone(self, _dt=0) -> None:
        self._remember_save_event = None
        if not self.remember_me:
            return
        try:
            remembered = session.get_remember_me() or {}
            persisted = session.set_remember_me(
                self._remember_pending_phone,
                first_name=str(remembered.get("first_name") or "").strip(),
            )
            self._set_remember_storage_feedback(persisted)
        except Exception:
            self._set_remember_storage_feedback(False)

    def _set_remember_storage_feedback(self, persisted) -> None:
        # Never include the number in feedback; only report secure storage status.
        if persisted is False:
            self.feedback_text = "Could not securely save your number on this device. Keep Remember Me on and try again."
            self.feedback_color = (0.95, 0.58, 0.42, 1)
        elif persisted is True and "securely save your number" in str(self.feedback_text or "").lower():
            self.feedback_text = ""
            self.feedback_color = (0.74, 0.76, 0.80, 1)

    def submit(self):
        self.login()

    def toggle_remember(self, *args):
        active = False
        for value in reversed(args):
            if isinstance(value, bool):
                active = value
                break
            if hasattr(value, "active"):
                active = bool(getattr(value, "active"))
                break
        self.remember_me = bool(active)
        if not getattr(self, "_remember_controls_ready", False):
            return
        remember_event = getattr(self, "_remember_save_event", None)
        if not self.remember_me and remember_event is not None:
            remember_event.cancel()
            self._remember_save_event = None
        previous = bool(getattr(self, "_remember_persisted_enabled", not self.remember_me))
        try:
            persisted = session.set_remember_me_enabled(self.remember_me) is True
        except Exception:
            persisted = False
        if not persisted:
            # Do not show an unchecked state while the old encrypted number
            # may still exist on disk. Keep the visible choice consistent with
            # the last confirmed secure-storage state.
            self.remember_me = previous
            self._sync_auth_controls()
            self._set_remember_storage_feedback(False)
            return
        self._remember_persisted_enabled = bool(self.remember_me)
        self._set_remember_storage_feedback(True)
        if self.remember_me:
            self._persist_remembered_phone(self._get_text("momo_input"))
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

        # Persist the account identifier before starting the asynchronous
        # request. If Android force-closes the app or the network request times
        # out, the next launch can still restore the number. The PIN is never
        # passed to the remember-me storage path.
        if bool(getattr(self, "remember_me", True)):
            self._save_remember_me(momo_number, {})

        self._set_loading(True)
        self._login_inflight = True
        generation = self._login_generation
        worker = Thread(
            target=self._login_worker,
            args=(momo_number, pin, generation),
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

    def _login_worker(self, momo_number: str, pin: str, generation: int) -> None:
        try:
            result = self.controller.login(momo_number, pin, defer_apply=True)
        except Exception as exc:
            message = extract_backend_message(
                exc,
                fallback="Login failed. Please try again.",
            )
            Clock.schedule_once(lambda _dt, msg=message, gen=generation: self._finish_login_failure(msg, gen))
            return

        Clock.schedule_once(
            lambda _dt, res=result, momo=momo_number, gen=generation: self._apply_login_response(
                momo,
                res,
                gen,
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

    def _apply_login_response(self, momo_number: str, result: dict, generation: int | None = None) -> None:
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
                else:
                    try:
                        session.clear_remember_me()
                    except Exception:
                        pass
                self.show_message("Welcome back! You are signed in.")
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
                if not self._go_to_screen(target_screen, fallback=""):
                    self._schedule_authenticated_navigation(target_screen)
                return

            self._show_login_error(result)
        except Exception:
            self._show_login_error("Login failed. Please try again.", fallback="Login failed. Please try again.")
        finally:
            self._set_loading(False)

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
            persisted = session.set_remember_me(
                momo_number,
                first_name=first_name,
            )
            self._set_remember_storage_feedback(persisted)
        except Exception:
            self._set_remember_storage_feedback(False)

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

