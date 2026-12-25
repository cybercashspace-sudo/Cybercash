from __future__ import annotations

import threading
import re

from kivy.clock import Clock
from kivy.lang import Builder
from kivy.metrics import dp, sp
from kivy.properties import BooleanProperty, StringProperty
from kivymd.app import MDApp
from kivymd.uix.boxlayout import MDBoxLayout
from kivymd.uix.button import MDRaisedButton
from kivymd.uix.label import MDLabel
from kivymd.uix.selectioncontrol import MDSwitch
from kivymd.uix.textfield import MDTextField

from api.auth import logout
from api.client import api_client
from core.bottom_nav import BottomNavBar
from core.navigation import navigate
from core.popup_manager import show_confirm_dialog, show_custom_dialog, show_message_dialog
from core.screen_actions import ActionScreen
from core.app_updates import installed_app_version, open_external_url
from core.session import session
from utils.network import normalize_ghana_number

from widgets import GlassCard
KV = """
#:import dp kivy.metrics.dp
#:import sp kivy.metrics.sp
#:import GlassCard widgets.GlassCard
#:set BG (0.043, 0.059, 0.078, 1)
#:set CARD (0.075, 0.096, 0.126, 0.96)
#:set CARD2 (0.085, 0.114, 0.142, 0.96)
#:set GOLD (0.831, 0.686, 0.216, 1)
#:set GREEN (0.122, 0.239, 0.169, 1)
#:set TEXT_MAIN (0.96, 0.97, 0.98, 1)
#:set TEXT_SUB (0.69, 0.73, 0.78, 1)
#:set BRAND_GOLD GOLD
#:set PROFILE_BG CARD2

<SettingsItem>:
    size_hint_y: None
    height: dp(86)
    radius: [dp(22)]
    padding: dp(16)
    spacing: dp(12)
    md_bg_color: PROFILE_BG
    line_color: (1, 1, 1, 0.12)

    MDBoxLayout:
        orientation: "horizontal"
        spacing: dp(12)

        MDIcon:
            icon: root.icon
            theme_text_color: "Custom"
            text_color: BRAND_GOLD
            size_hint: None, None
            size: dp(30), dp(30)
            pos_hint: {"center_y": .5}

        MDBoxLayout:
            orientation: "vertical"
            spacing: dp(2)

            MDLabel:
                text: root.text
                font_style: "Subtitle1"
                bold: True
                theme_text_color: "Custom"
                text_color: TEXT_MAIN

            MDLabel:
                text: root.secondary
                theme_text_color: "Hint"
                font_size: sp(12)

        MDIcon:
            icon: "chevron-right"
            theme_text_color: "Custom"
            text_color: TEXT_SUB
            size_hint: None, None
            size: dp(24), dp(24)
            pos_hint: {"center_y": .5}

<SettingsScreen>:
    MDBoxLayout:
        orientation: "vertical"

        canvas.before:
            Color:
                rgba: app.ui_background
            Rectangle:
                pos: self.pos
                size: self.size

        PullRefreshScrollView:
            root_layout: root
            refresh_callback: root.pull_to_refresh
            spinner_color: app.gold
            circle_color: app.ui_background
            do_scroll_x: False
            bar_width: 0

            MDBoxLayout:
                orientation: "vertical"
                size_hint_y: None
                height: self.minimum_height
                padding: [dp(20), dp(20), dp(20), dp(120)]
                spacing: dp(20)

                MDLabel:
                    text: "SETTINGS"
                    font_style: "H5"
                    bold: True
                    theme_text_color: "Custom"
                    text_color: BRAND_GOLD
                    adaptive_height: True

                GlassCard:
                    size_hint_y: None
                    height: dp(140)
                    radius: [dp(25)]
                    md_bg_color: PROFILE_BG
                    elevation: 0

                    MDBoxLayout:
                        spacing: dp(15)
                        padding: dp(15)

                        FitImage:
                            source: "assets/profile.png"
                            size_hint: None, None
                            size: dp(80), dp(80)
                            radius: [dp(40)]
                            pos_hint: {"center_y": .5}

                        MDBoxLayout:
                            orientation: "vertical"
                            pos_hint: {"center_y": .5}
                            MDLabel:
                                text: app.user_name
                                font_style: "H5"
                                bold: True
                                theme_text_color: "Custom"
                                text_color: TEXT_MAIN
                            MDLabel:
                                text: app.user_email
                                theme_text_color: "Hint"

                SettingsItem:
                    text: "Profile"
                    secondary: "Manage your personal info"
                    icon: "account-cog"
                    on_release: root.open_section("Profile")

                SettingsItem:
                    text: "Notifications"
                    secondary: "Alerts & preferences"
                    icon: "bell-outline"
                    on_release: root.open_section("Notifications")

                SettingsItem:
                    text: "Security"
                    secondary: "PIN & Privacy"
                    icon: "shield-lock-outline"
                    on_release: root.open_section("Security")

                SettingsItem:
                    text: "Help & Support"
                    secondary: "FAQs and contact us"
                    icon: "help-circle-outline"
                    on_release: root.open_section("Support")

                SettingsItem:
                    text: "About App"
                    secondary: "Version & legal"
                    icon: "information-outline"
                    on_release: root.open_section("About")

                SettingsItem:
                    text: "Logout"
                    secondary: "Secure session logout"
                    icon: "logout-variant"
                    on_release: root.confirm_logout()

                MDBoxLayout:
                    orientation: "vertical"
                    size_hint_y: None
                    adaptive_height: True
                    spacing: dp(4)
                    padding: [dp(8), dp(20), dp(8), 0]

                    MDLabel:
                        text: "Cyber Cash Technologies Ltd."
                        halign: "center"
                        theme_text_color: "Hint"
                        font_size: sp(12 * root.text_scale)
                        size_hint_y: None
                        adaptive_height: True
                        text_size: self.width, None

                    MDLabel:
                        text: root.app_version
                        halign: "center"
                        theme_text_color: "Hint"
                        font_size: sp(11 * root.text_scale)
                        size_hint_y: None
                        adaptive_height: True
                        text_size: self.width, None

                    MDLabel:
                        text: "Copyright 2026. All rights reserved."
                        halign: "center"
                        theme_text_color: "Hint"
                        font_size: sp(10 * root.text_scale)
                        size_hint_y: None
                        adaptive_height: True
                        text_size: self.width, None

        BottomNavBar:
            nav_variant: "default"
            active_target: "settings"
            layout_scale: root.layout_scale
            text_scale: root.text_scale
            icon_scale: root.icon_scale
            bar_color: app.ui_surface
            active_color: app.gold
            inactive_color: app.ui_text_secondary
"""

class SettingsItem(GlassCard):
    text = StringProperty()
    secondary = StringProperty()
    icon = StringProperty()


class SettingsScreen(ActionScreen):
    is_admin_gate = BooleanProperty(False)
    biometric_enabled = BooleanProperty(False)
    role_badge = StringProperty("USER MODE")
    app_version = StringProperty("Version 1.0.3")

    def on_kv_post(self, _base_widget):
        super().on_kv_post(_base_widget)
        self.refresh_admin_gate()

    def on_pre_enter(self):
        # Refresh local data
        app = MDApp.get_running_app()
        self.refresh_admin_gate()
        version_name, _build_number = installed_app_version()
        self.app_version = f"Version {version_name}"
        self.load_settings()

    def _show_popup(self, title: str, message: str, on_close=None):
        show_message_dialog(self, title=title, message=message, close_label="Close", on_close=on_close)

    def refresh_admin_gate(self) -> None:
        app = MDApp.get_running_app()
        self.is_admin_gate = bool(getattr(app, "is_admin", False))
        self.role_badge = "ADMIN MODE" if self.is_admin_gate else "USER MODE"

    def open_section(self, section_name: str):
        """Handles navigation to specific settings sub-sections/dialogs."""
        if section_name == "Security":
            self.open_security_dialog()
        elif section_name == "Profile":
            self._go_to_screen("profile")
        elif section_name == "Notifications":
            self.open_notification_preferences()
        elif section_name == "Support":
            self.open_support_group()
        elif section_name == "About":
            self.open_about_page()
        else:
            self._show_popup(section_name, f"Manage your {section_name.lower()} settings. This section is coming soon.")

    def open_support_group(self) -> None:
        """Open the official CYBER CASH WhatsApp support group."""
        if not open_external_url(
            "https://chat.whatsapp.com/LNkUaZ0k8i9DS72a3QXtXM?s=cl&p=a&iam=2"
        ):
            self._show_popup(
                "Help & Support",
                "The WhatsApp support group could not be opened. Please check your connection and try again.",
            )

    def open_about_page(self) -> None:
        """Open the official CYBER CASH app download page."""
        if not open_external_url("https://www.cybercash.space/"):
            self._show_popup(
                "About App",
                "The CYBER CASH download page could not be opened. Please try again.",
            )

    def _go_to_screen(self, screen_name: str) -> None:
        app = MDApp.get_running_app()
        if app is not None and hasattr(app, "go_to_screen"):
            app.go_to_screen(screen_name, fallback="settings", transition_style="slide_left")
            return
        if self.manager is not None and self.manager.has_screen(screen_name):
            navigate(self.manager, screen_name, fallback="settings", transition_style="slide_left")

    def open_notification_preferences(self) -> None:
        """Explain the account's supported notification delivery settings."""
        app = MDApp.get_running_app()
        email = str(getattr(app, "user_email", "") or "").strip() if app else ""
        content = MDBoxLayout(
            orientation="vertical",
            adaptive_height=True,
            spacing=dp(14),
            padding=dp(18),
        )
        content.add_widget(
            MDLabel(
                text="Email alerts are enabled",
                bold=True,
                theme_text_color="Primary",
                font_size=sp(16),
                adaptive_height=True,
            )
        )
        content.add_widget(
            MDLabel(
                text=(
                    "Verification codes, security notices, and transaction updates are sent "
                    "to your account email. Email delivery stays on to help protect your account; "
                    "SMS alerts are unavailable."
                ),
                theme_text_color="Secondary",
                font_size=sp(13),
                adaptive_height=True,
                text_size=(dp(300), None),
            )
        )
        content.add_widget(
            MDLabel(
                text=f"Delivery email: {email or 'Add an email in your profile'}",
                theme_text_color="Primary",
                font_size=sp(13),
                adaptive_height=True,
                text_size=(dp(300), None),
            )
        )
        content.add_widget(
            MDRaisedButton(
                text="Update account email",
                size_hint_x=1,
                on_release=lambda *_args: self.open_profile_from_notifications(),
            )
        )
        show_custom_dialog(self, title="Notification Settings", content_cls=content)

    def open_profile_from_notifications(self) -> None:
        dialog = getattr(self, "_active_dialog", None)
        if dialog is not None:
            try:
                dialog.dismiss()
            except Exception:
                pass
        self._go_to_screen("profile")

    def open_security_dialog(self):
        """Show safe, working privacy and PIN recovery controls."""
        app = MDApp.get_running_app()
        content = MDBoxLayout(
            orientation="vertical",
            adaptive_height=True,
            spacing=dp(14),
            padding=dp(18),
        )

        privacy_row = MDBoxLayout(
            orientation="horizontal",
            size_hint_y=None,
            height=dp(48),
            spacing=dp(12),
        )
        privacy_label = MDLabel(
            text="Hide app preview in recent apps",
            theme_text_color="Primary",
            adaptive_height=True,
        )
        privacy_switch = MDSwitch(
            size_hint=(None, None),
            size=(dp(48), dp(32)),
        )
        # MDSwitch dispatches on_active during construction; an active kwarg can
        # run that handler before its KV thumb exists on Android.
        privacy_switch.active = bool(getattr(app, "privacy_mode", True)) if app else True

        def _save_privacy_mode(_instance, enabled):
            if app is not None:
                try:
                    app.privacy_mode = bool(enabled)
                except Exception:
                    privacy_switch.unbind(active=_save_privacy_mode)
                    privacy_switch.active = not bool(enabled)
                    privacy_switch.bind(active=_save_privacy_mode)
                    self._show_popup(
                        "Privacy setting unavailable",
                        "We couldn't update this setting. Please try again.",
                    )

        privacy_switch.bind(active=_save_privacy_mode)
        privacy_row.add_widget(privacy_label)
        privacy_row.add_widget(privacy_switch)
        content.add_widget(privacy_row)
        fingerprint_row = MDBoxLayout(
            orientation="horizontal",
            size_hint_y=None,
            height=dp(48),
            spacing=dp(10),
        )
        fingerprint_label = MDLabel(
            text="Fingerprint sign-in",
            theme_text_color="Primary",
            valign="center",
        )
        fingerprint_switch = MDSwitch(size_hint=(None, None), size=(dp(48), dp(32)))
        from core.biometric import fingerprint_credential_available
        sealed_blob = session.get_biometric_pin_blob()
        self.biometric_enabled = bool(
            sealed_blob and fingerprint_credential_available(sealed_blob)
        )
        fingerprint_switch.active = self.biometric_enabled
        fingerprint_switch.bind(active=self._on_fingerprint_switch)
        self._fingerprint_switch = fingerprint_switch
        fingerprint_row.add_widget(fingerprint_label)
        fingerprint_row.add_widget(fingerprint_switch)
        content.add_widget(fingerprint_row)
        content.add_widget(
            MDLabel(
                text="Save an encrypted PIN credential that only your enrolled fingerprint can unlock.",
                theme_text_color="Secondary",
                font_size=sp(12),
                adaptive_height=True,
                text_size=(dp(300), None),
            )
        )
        content.add_widget(
            MDLabel(
                text=(
                    "Protect transactions with your PIN. Reset it using an email verification code."
                ),
                theme_text_color="Secondary",
                font_size=sp(13),
                adaptive_height=True,
                text_size=(dp(300), None),
            )
        )
        content.add_widget(
            MDRaisedButton(
                text="Reset transaction PIN",
                size_hint_x=1,
                on_release=lambda *_args: self.open_pin_reset(),
            )
        )
        content.add_widget(
            MDRaisedButton(
                text="Verify identity to become an Agent",
                size_hint_x=1,
                on_release=lambda *_args: self.open_agent_kyc(),
            )
        )

        show_custom_dialog(self, title="Security", content_cls=content)

    def _restore_fingerprint_switch(self, enabled: bool) -> None:
        self.biometric_enabled = bool(enabled)
        switch = getattr(self, "_fingerprint_switch", None)
        if switch is not None:
            switch.active = self.biometric_enabled
            switch.disabled = False

    def _on_fingerprint_switch(self, _switch, enabled: bool) -> None:
        requested = bool(enabled)
        if requested == self.biometric_enabled:
            return
        switch = getattr(self, "_fingerprint_switch", None)
        if switch is not None:
            switch.disabled = True
        if requested:
            self._begin_fingerprint_enrollment()
        else:
            threading.Thread(target=self._disable_fingerprint_worker, daemon=True).start()

    def _fingerprint_identity(self) -> str:
        value = str(getattr(self, "_fingerprint_momo", "") or "").strip()
        if not value:
            user = session.get_user() or {}
            if isinstance(user, dict):
                value = str(
                    user.get("momo_number")
                    or user.get("phone_number")
                    or user.get("phone")
                    or user.get("mobile")
                    or ""
                ).strip()
        normalized = normalize_ghana_number(value)
        return normalized if re.fullmatch(r"0[0-9]{9}", normalized) else ""

    def _begin_fingerprint_enrollment(self) -> None:
        from core.biometric import fingerprint_available
        if not fingerprint_available():
            self._restore_fingerprint_switch(False)
            self._show_popup(
                "Fingerprint Unavailable",
                "Set up a fingerprint in your Android device settings, then try again.",
            )
            return
        momo_number = self._fingerprint_identity()
        if not re.fullmatch(r"0[0-9]{9}", momo_number):
            self._restore_fingerprint_switch(False)
            self._show_popup(
                "Fingerprint Setup Unavailable",
                "Your account phone number is unavailable. Sign in again, then try fingerprint setup.",
            )
            return

        switch = getattr(self, "_fingerprint_switch", None)
        self.biometric_enabled = False
        if switch is not None:
            switch.active = False
            switch.disabled = True

        content = MDBoxLayout(
            orientation="vertical",
            adaptive_height=True,
            spacing=dp(12),
            padding=[dp(8), dp(8), dp(8), dp(8)],
        )
        content.add_widget(
            MDLabel(
                text="Enter your current 4-digit PIN once. Cyber Cash will verify it, then encrypt it with an Android Keystore key that only your fingerprint can unlock.",
                theme_text_color="Secondary",
                adaptive_height=True,
                text_size=(dp(300), None),
            )
        )
        pin_field = MDTextField(
            hint_text="Current 4-digit PIN",
            password=True,
            input_filter="int",
            max_text_length=4,
            size_hint_y=None,
            height=dp(56),
        )
        content.add_widget(pin_field)
        dialog_state = {"submitted": False}

        def _continue(*_args):
            pin_value = str(pin_field.text or "").strip()
            if not re.fullmatch(r"[0-9]{4}", pin_value):
                self._show_popup("Check Your PIN", "Enter your current 4-digit PIN to continue.")
                return
            dialog_state["submitted"] = True
            popup = getattr(self, "_active_dialog", None)
            if popup is not None:
                popup.dismiss()
            pin_field.text = ""
            try:
                threading.Thread(
                    target=self._verify_fingerprint_pin_worker,
                    args=(momo_number, pin_value),
                    daemon=True,
                    name="cybercash-fingerprint-enrollment",
                ).start()
            except Exception:
                self._restore_fingerprint_switch(False)
                self._show_popup(
                    "Fingerprint Setup Failed",
                    "Secure fingerprint setup could not start. Please try again.",
                )

        content.add_widget(
            MDRaisedButton(
                text="Verify PIN and Continue",
                size_hint_x=1,
                on_release=_continue,
            )
        )

        def _closed():
            if not dialog_state["submitted"]:
                self._restore_fingerprint_switch(False)

        show_custom_dialog(
            self,
            title="Set Up Fingerprint Sign-In",
            content_cls=content,
            on_close=_closed,
        )

    def _verify_fingerprint_pin_worker(self, momo_number: str, pin: str) -> None:
        verified = False
        pin_value = pin
        try:
            from features.auth.auth_controller import AuthController
            result = AuthController().login(momo_number, pin, defer_apply=True)
            verified = bool(isinstance(result, dict) and result.get("access_token"))
            result = None
        except Exception:
            verified = False
        finally:
            pin = ""
        Clock.schedule_once(
            lambda _dt, ok=verified, momo=momo_number, value=pin_value:
            self._finish_fingerprint_pin_check(ok, momo, value)
        )
        pin_value = ""

    def _finish_fingerprint_pin_check(self, verified: bool, momo_number: str, pin: str) -> None:
        if not verified:
            self._restore_fingerprint_switch(False)
            self._show_popup(
                "PIN Could Not Be Verified",
                "The current PIN was not accepted. Check it and try fingerprint setup again.",
            )
            return
        import json
        from core.biometric import encrypt_payload
        payload = json.dumps(
            {"momo_number": momo_number, "pin": pin},
            separators=(",", ":"),
        )
        pin = ""
        started = encrypt_payload(
            payload,
            lambda state, sealed: Clock.schedule_once(
                lambda _dt, result=state, blob=sealed:
                self._finish_fingerprint_enrollment(result, blob)
            ),
        )
        payload = ""
        if not started:
            self._restore_fingerprint_switch(False)
            self._show_popup(
                "Fingerprint Setup Failed",
                "The secure fingerprint operation could not start. Please try again.",
            )

    def _finish_fingerprint_enrollment(self, status: str, sealed_blob: str) -> None:
        if status == "success" and session.set_biometric_pin_blob(sealed_blob):
            self._restore_fingerprint_switch(True)
            self._show_popup(
                "Fingerprint Sign-In Ready",
                "Your PIN is encrypted on this device and can only be used after fingerprint verification. Cyber Cash still requests a fresh sign-in token.",
            )
            return
        if status in {"key_invalid", "corrupt", "success"}:
            session.clear_biometric_pin_blob()
            from core.biometric import delete_local_key
            delete_local_key()
        self._restore_fingerprint_switch(False)
        if status == "cancelled":
            return
        if status == "success":
            message = "The encrypted fingerprint credential could not be saved. Please try again."
        elif status == "unavailable":
            message = "Fingerprint is unavailable. Check your device settings and try again."
        else:
            message = "Fingerprint setup did not complete. Please try again."
        self._show_popup("Fingerprint Setup Failed", message)

    def _disable_fingerprint_worker(self) -> None:
        from core.biometric import delete_local_key
        blob_cleared = session.clear_biometric_pin_blob()
        key_deleted = delete_local_key()
        ok = blob_cleared and key_deleted
        Clock.schedule_once(
            lambda _dt, success=ok: self._finish_fingerprint_disable(success)
        )

    def _finish_fingerprint_disable(self, ok: bool) -> None:
        if ok:
            self._restore_fingerprint_switch(False)
            self._show_popup("Fingerprint Sign-In Disabled", "Your PIN will be required the next time you sign in.")
        else:
            self._restore_fingerprint_switch(bool(session.get_biometric_pin_blob()))
            self._show_popup("Could Not Disable Fingerprint", "Secure fingerprint sign-in could not be disabled. Please try again.")

    def open_agent_kyc(self) -> None:
        dialog = getattr(self, "_active_dialog", None)
        if dialog is not None:
            try:
                dialog.dismiss()
            except Exception:
                pass
        self._go_to_screen("agent_kyc")

    def open_pin_reset(self) -> None:
        dialog = getattr(self, "_active_dialog", None)
        if dialog is not None:
            try:
                dialog.dismiss()
            except Exception:
                pass
        self._go_to_screen("reset_pin")

    def load_settings(self) -> None:
        if getattr(self, "_loading_settings", False):
            return
        self._loading_settings = True
        self._load_seq = int(getattr(self, "_load_seq", 0)) + 1
        seq = self._load_seq
        self._set_feedback("Loading your settings...", "info")
        threading.Thread(target=self._load_settings_worker, args=(seq,), daemon=True).start()

    def _load_settings_worker(self, seq: int) -> None:
        # Fetch both user profile and settings
        profile = self._request("GET", "/auth/me")
        settings_res = self._request("GET", "/settings/me")
        platform_res = (False, {})
        
        Clock.schedule_once(lambda _dt: self._apply_loaded_settings(seq, profile, settings_res))

    def _apply_loaded_settings(self, seq: int, user_result, platform_result) -> None:
        if seq != int(getattr(self, "_load_seq", 0)):
            return
        self._loading_settings = False

        user_ok, user_payload = user_result
        if not user_ok:
            self._set_feedback(self._extract_detail(user_payload) or "Unable to load your settings.", "error")
            return

        app = MDApp.get_running_app()
        if isinstance(user_payload, dict):
            app.user_name = user_payload.get("full_name") or user_payload.get("first_name") or app.user_name
            app.user_email = user_payload.get("email") or app.user_email
            app.is_admin = bool(user_payload.get("is_admin"))
            self._fingerprint_momo = str(
                user_payload.get("momo_number") or user_payload.get("phone_number") or ""
            ).strip()
            self.refresh_admin_gate()

        settings_ok, settings_payload = platform_result
        if settings_ok and isinstance(settings_payload, dict):
            self._apply_user_settings(settings_payload)
        self._set_feedback("Settings loaded.", "success")

    def _apply_user_settings(self, payload: dict) -> None:
        from core.biometric import fingerprint_credential_available
        sealed_blob = session.get_biometric_pin_blob()
        self.biometric_enabled = bool(
            sealed_blob and fingerprint_credential_available(sealed_blob)
        )

    def _apply_platform_settings(self, payload: dict) -> None:
        self._set_text("admin_registration_fee_input", payload.get("agent_registration_fee", 100.0), "100")
        self._set_text("platform_fee_rate_input", payload.get("platform_fee_percentage", 0.01), "0.01")
        self._set_text("admin_withdrawal_limit_input", payload.get("withdrawal_limit", 1000.0), "1000")
        self._set_text("fraud_threshold_input", payload.get("fraud_threshold", 1000.0), "1000")
        self._set_text("commission_rate_input", payload.get("commission_rate", 0.02), "0.02")

    def _set_switch(self, name: str, value) -> None:
        widget = self.ids.get(name)
        if widget is not None:
            widget.active = bool(value)

    def _set_text(self, name: str, value, default: str = "") -> None:
        widget = self.ids.get(name)
        if widget is None:
            return
        widget.text = default if value is None else str(value)

    def _read_bool(self, name: str, default: bool = False) -> bool:
        widget = self.ids.get(name)
        return bool(getattr(widget, "active", default)) if widget is not None else bool(default)

    def _read_text(self, name: str, default: str = "") -> str:
        widget = self.ids.get(name)
        value = str(getattr(widget, "text", "") or "").strip() if widget is not None else ""
        return value or default

    def _read_float(self, name: str, default: float = 0.0) -> float:
        raw = self._read_text(name, "")
        if not raw:
            return float(default)
        try:
            return float(raw)
        except (TypeError, ValueError):
            return float(default)

    def save_settings(self) -> None:
        if getattr(self, "_saving_settings", False):
            return
        self._saving_settings = True
        self._save_seq = int(getattr(self, "_save_seq", 0)) + 1
        seq = self._save_seq

        user_payload = {
            "otp": self._read_bool("otp_switch"),
            "auto_settle": self._read_bool("auto_settle_switch"),
            "sms_alerts": self._read_bool("sms_alerts_switch"),
            "email_alerts": self._read_bool("email_alerts_switch"),
            "transaction_pin": self._read_bool("transaction_pin_switch"),
            "device_binding": self._read_bool("device_binding_switch"),
            "login_alerts": self._read_bool("login_alerts_switch"),
            "push_notifications": self._read_bool("push_notifications_switch"),
            "fraud_alerts": self._read_bool("fraud_alerts_switch"),
            "withdrawal_limit": self._read_float("withdrawal_limit_input", 2000.0),
            "default_payout_method": self._read_text("payout_method_input", "momo").lower(),
            "preferred_currency": self._read_text("preferred_currency_input", "GHS").upper(),
            "fee_display": self._read_bool("fee_display_switch"),
        }

        platform_payload = None
        if self.is_admin_gate:
            platform_payload = {
                "agent_registration_fee": self._read_float("admin_registration_fee_input", 100.0),
                "platform_fee_percentage": self._read_float("platform_fee_rate_input", 0.01),
                "withdrawal_limit": self._read_float("admin_withdrawal_limit_input", 1000.0),
                "fraud_threshold": self._read_float("fraud_threshold_input", 1000.0),
                "commission_rate": self._read_float("commission_rate_input", 0.02),
            }

        self._set_feedback("Saving settings...", "info")
        threading.Thread(target=self._save_settings_worker, args=(seq, user_payload, platform_payload), daemon=True).start()

    def _save_settings_worker(self, seq: int, user_payload: dict, platform_payload: dict | None) -> None:
        user_result = self._request("PUT", "/settings/me", payload=user_payload)
        platform_result = (False, {})
        if platform_payload is not None:
            platform_result = self._request("PUT", "/settings/platform", payload=platform_payload)
        Clock.schedule_once(lambda _dt: self._apply_save_results(seq, user_result, platform_result))

    def _apply_save_results(self, seq: int, user_result, platform_result) -> None:
        if seq != int(getattr(self, "_save_seq", 0)):
            return
        self._saving_settings = False

        user_ok, user_payload = user_result
        if not user_ok:
            error_message = self._extract_detail(user_payload) or "Unable to save settings."
            self._set_feedback(error_message, "error")
            self._show_popup("Save Failed", error_message)
            return

        if isinstance(user_payload, dict):
            self._apply_user_settings(user_payload)

        if self.is_admin_gate:
            platform_ok, platform_payload = platform_result
            if not platform_ok:
                error_message = self._extract_detail(platform_payload) or "Unable to save admin settings."
                self._set_feedback(error_message, "error")
                self._show_popup("Save Failed", error_message)
                return
            if isinstance(platform_payload, dict):
                self._apply_platform_settings(platform_payload)

        self._set_feedback("Settings saved successfully.", "success")
        self._show_popup("Settings Saved", "Your settings have been updated successfully.")

    def open_change_pin_help(self):
        self._show_popup(
            "Change Transaction PIN",
            "The backend already supports PIN changes. If you want, I can add a dedicated PIN change form next.",
        )

    def confirm_logout(self):
        show_confirm_dialog(
            self,
            title="Confirm Sign Out",
            message="Do you want to sign out now? Your account will remain active.",
            confirm_label="Sign Out",
            cancel_label="Cancel",
            on_confirm=self.perform_logout,
        )

    @staticmethod
    def _send_remote_logout(token: str) -> None:
        if not token:
            return
        try:
            logout(token)
        except Exception:
            # Local logout already completed; remote cleanup is best effort.
            return

    def perform_logout(self):
        app = MDApp.get_running_app()
        token = str(getattr(app, "access_token", "") or "").strip()
        app.reset_session_state(clear_wallet_state=True)
        if token:
            threading.Thread(
                target=self._send_remote_logout,
                args=(token,),
                daemon=True,
                name="cybercash-remote-logout",
            ).start()

        self._show_popup(
            "Signed Out",
            "You have been signed out successfully.",
            on_close=self._return_to_login,
        )

    def _return_to_login(self) -> None:
        app = MDApp.get_running_app()
        go_to_screen = getattr(app, "go_to_screen", None)
        if callable(go_to_screen):
            go_to_screen("login", fallback="", transition_style="fade")
        elif self.manager:
            navigate(self.manager, "login", fallback="", transition_style="fade")


Builder.load_string(KV)
