import os
import threading
import logging
import time
from importlib import import_module
from pathlib import Path

from core.bootstrap import ensure_runtime_bootstrap

ensure_runtime_bootstrap(Path(__file__).resolve().parent)

# Performance Tuning for Low-End Devices
from kivy.config import Config
Config.set('graphics', 'max_fps', '30')  # Lower idle rendering load and battery use
Config.set('graphics', 'multisamples', '0') # Disable anti-aliasing to save GPU cycles

# Android 14+ can emit noisy SDL HID receiver errors while probing gamepads.
os.environ.setdefault("SDL_JOYSTICK_HIDAPI", "0")
os.environ.setdefault("SDL_HINT_JOYSTICK_HIDAPI", "0")

from kivy.clock import Clock
from kivy.properties import BooleanProperty, ColorProperty, StringProperty
from kivy.uix.screenmanager import FadeTransition, ScreenManager
from kivymd.app import MDApp

from kivy.utils import platform

from core.silent_touch import install_silent_touch
from core.config import config as app_config
from core.logger import get_logger
from core.session import session
from core.session_lifecycle import (
    background_idle_expired,
    login_required_after_restart,
    SESSION_IDLE_TIMEOUT_SECONDS,
)
from core.event_bus import EventBus
from core.navigation import navigate
from core.popup_manager import show_confirm_dialog, show_message_dialog
import storage as app_storage

install_silent_touch()

from core.kivymd_compat import (
    install_kivymd_font_style_compat,
    register_font_style_aliases,
)
from core.theme_manager import ThemeManager
from core.app_state import AppState
from core.network import NetworkManager
from features.home.home_controller import HomeController
from features.notifications.notification_controller import NotificationController
from api.client import FAST_TIMEOUT, api_client

install_kivymd_font_style_compat()

logger = get_logger("cybercash.app")
LOAN_TERMS_VERSION = "2026-11-v2"


def _install_snackbar_compat() -> None:
    try:
        snackbar_module = import_module("kivymd.uix.snackbar")
    except Exception:
        logging.exception("Failed to import KivyMD snackbar module for compatibility")
        return

    if hasattr(snackbar_module, "MDSnackbarText"):
        return

    def _snackbar_text(*args, **kwargs):
        try:
            from kivymd.uix.label import MDLabel as _SnackbarText
        except Exception:
            from kivy.uix.label import Label as _SnackbarText
        return _SnackbarText(*args, **kwargs)

    snackbar_module.MDSnackbarText = _snackbar_text


_install_snackbar_compat()

from features.notifications.notification_manager import notification_manager
from core.device_notifications import show_device_notification

from screens.splash_screen import SplashScreen
from storage import (
    get_token,
    clear_token,
    get_privacy_mode,
    save_privacy_mode,
    get_app_run_marker,
    save_app_run_marker,
    get_app_backgrounded_at,
    save_app_backgrounded_at,
)
from theme import CyberTheme

from kivy.cache import Cache

# Prevent third-party logging formatting failures from flooding stderr and freezing UI.
logging.raiseExceptions = False
logging.getLogger("urllib3").setLevel(logging.WARNING)
logging.getLogger("requests").setLevel(logging.WARNING)


SCREEN_SPECS = {
    "login": ("screens.login", "LoginScreen"),
    "register": ("screens.register", "RegisterScreen"),
    "otp": ("screens.otp", "OTPScreen"),
    "reset_pin": ("screens.reset_pin", "ResetPinScreen"),
    "home": ("screens.dashboard", "DashboardScreen"),
    "wallet": ("screens.wallet", "WalletScreen"),
    "deposit": ("screens.wallet", "DepositScreen"),
    "withdraw": ("screens.wallet", "WithdrawScreen"),
    # Keep the service screens aligned with the versions packaged in the reference APK.
    # The bundle screen also handles the authenticated live catalog and agent entry path.
    "airtime": ("screens.airtime", "AirtimeScreen"),
    "data_bundle": ("screens.data_bundle", "DataBundleScreen"),
    "p2p_transfer": ("screens.p2p_transfer", "P2PTransferScreen"),
    "agent": ("screens.agent", "AgentScreen"),
    "agent_afa_registration": ("features.agent.agent_service_forms", "AgentAfaRegistrationScreen"),
    "agent_results_checker": ("features.agent.agent_service_forms", "AgentResultsCheckerScreen"),
    "agent_cash_withdrawal": ("features.agent.agent_service_forms", "AgentCashWithdrawalScreen"),
    "agent_cash_deposit": ("features.agent.agent_service_forms", "AgentCashDepositScreen"),
    "airtime_2_cash": ("screens.airtime_cash", "AirtimeCashScreen"),
    "loans": ("screens.loans", "LoanScreen"),
    "investments": ("screens.investments", "InvestmentScreen"),
    "escrow": ("screens.escrow", "EscrowScreen"),
    "virtual_card": ("screens.cards", "VirtualCardScreen"),
    "btc": ("features.bitcoin.bitcoin_screen", "BitcoinScreen"),
    "bitcoin": ("features.bitcoin.bitcoin_screen", "BitcoinScreen"),
    "pay_bills": ("screens.pay_bills", "PayBillsScreen"),
    "transactions": ("features.transactions.transaction_screen", "TransactionScreen"),
    "notifications": ("features.notifications.notification_screen", "NotificationScreen"),
    "profile": ("screens.profile", "ProfileScreen"),
    "settings": ("screens.settings", "SettingsScreen"),
    "agent_dashboard": ("features.agent.agent_dashboard", "AgentDashboard"),
    "agent_api": ("features.agent.agent_api_screen", "AgentApiScreen"),
    "agent_transactions": ("features.agent.agent_transactions", "AgentTransactionsScreen"),
    "agent_commissions": ("features.agent.commission_screen", "CommissionScreen"),
    "agent_kyc": ("features.agent.agent_kyc", "AgentKycScreen"),
    "loan_repayments": ("features.loans.repayment_screen", "RepaymentScreen"),
    "admin_dashboard": ("screens.admin_dashboard", "AdminDashboardScreen"),
    "admin_withdrawals": ("screens.admin_withdrawals", "AdminWithdrawalsScreen"),
    "admin_agents": ("screens.admin_agents", "AdminAgentsScreen"),
    "admin_agent_approvals": ("screens.admin_agent_approvals", "AdminAgentApprovalsScreen"),
    "admin_users": ("screens.admin_users", "AdminUsersScreen"),
    "admin_transactions": ("screens.admin_transactions", "AdminTransactionsScreen"),
    "admin_revenue": ("screens.admin_revenue", "AdminRevenueScreen"),
    "admin_fraud_alerts": ("screens.admin_fraud_alerts", "AdminFraudAlertsScreen"),
}

class AppScreenManager(ScreenManager):
    previous_screen = StringProperty("")
    _last_screen = ""

    def __init__(self, **kwargs):
        kwargs.setdefault("transition", FadeTransition(duration=0.12))
        super().__init__(**kwargs)

    def has_screen(self, name):
        if super().has_screen(name):
            return True
        app = MDApp.get_running_app()
        ensure_screen = getattr(app, "ensure_screen", None)
        return bool(ensure_screen and ensure_screen(str(name or "")))

    def on_current(self, _instance, value):
        previous = self._last_screen
        super().on_current(_instance, value)
        current = str(value or "")
        if previous and previous != current:
            self.previous_screen = previous
            logger.info("Navigation: %s -> %s", previous, current)
        elif current:
            logger.info("Navigation: %s", current)
        app = MDApp.get_running_app()
        app_state = getattr(app, "app_state", None) if app else None
        if isinstance(app_state, AppState):
            app_state.set_screen(current, previous)
        self._last_screen = current


RootScreenManager = AppScreenManager


class CyberCashApp(MDApp):
    theme_mode = StringProperty("Dark")
    privacy_mode = BooleanProperty(True)
    is_admin = BooleanProperty(False)
    is_agent_active = BooleanProperty(False)
    user_role = StringProperty("user")
    user_name = StringProperty("Cyber Cash User")
    user_email = StringProperty("support@cybercash.app")
    gold = ColorProperty(CyberTheme.GOLD)
    emerald = ColorProperty(CyberTheme.EMERALD)
    dark_bg = ColorProperty(CyberTheme.DARK_BG)
    card_bg = ColorProperty(CyberTheme.CARD_BG)
    success = ColorProperty(CyberTheme.SUCCESS)
    error = ColorProperty(CyberTheme.ERROR)
    btc = ColorProperty(CyberTheme.BTC)
    ui_background = ColorProperty([0.03, 0.05, 0.08, 1])
    ui_surface = ColorProperty([0.08, 0.10, 0.13, 0.96])
    ui_surface_soft = ColorProperty([0.11, 0.14, 0.18, 0.96])
    ui_glass = ColorProperty([1, 1, 1, 0.05])
    ui_glass_border = ColorProperty([1, 1, 1, 0.10])
    ui_overlay = ColorProperty([0.03, 0.03, 0.05, 0.90])
    ui_text_primary = ColorProperty([0.96, 0.96, 0.98, 1])
    ui_text_secondary = ColorProperty([0.74, 0.76, 0.80, 1])
    
    # Performance cache for loaded screens
    _screen_cache = {}
    # Debounce for heavy UI tasks
    _theme_task = None

    _warmup_started = False
    _loading_screen_name = ""
    _startup_complete = False
    _startup_attempts = 0
    _startup_request_event = None

    def apply_theme_palette(self, palette: dict) -> None:
        self.theme_mode = str(palette.get("mode", "Dark"))
        self.gold = list(palette.get("gold", CyberTheme.GOLD))
        self.emerald = list(palette.get("emerald", CyberTheme.EMERALD))
        self.dark_bg = list(palette.get("dark_bg", CyberTheme.DARK_BG))
        self.card_bg = list(palette.get("card_bg", CyberTheme.CARD_BG))
        self.success = list(palette.get("success", CyberTheme.SUCCESS))
        self.error = list(palette.get("error", CyberTheme.ERROR))
        self.btc = list(palette.get("btc", CyberTheme.BTC))
        self.ui_background = list(palette.get("bg_normal", palette.get("bg", self.ui_background)))
        self.ui_surface = list(palette.get("surface", self.ui_surface))
        self.ui_surface_soft = list(palette.get("surface_soft", self.ui_surface_soft))
        self.ui_glass = list(palette.get("glass", self.ui_glass))
        self.ui_glass_border = list(palette.get("glass_border", self.ui_glass_border))
        self.ui_overlay = list(palette.get("overlay", self.ui_overlay))
        self.ui_text_primary = list(palette.get("text_primary", self.ui_text_primary))
        self.ui_text_secondary = list(palette.get("text_secondary", self.ui_text_secondary))

    def toggle_theme(self):
        if self.theme_manager:
            # Delay theme toggle to keep UI responsive
            if self._theme_task:
                self._theme_task.cancel()
            self._theme_task = Clock.schedule_once(
                lambda dt: self.theme_manager.toggle(), 0.1)

    def _warm_backend(self) -> None:
        try:
            from api.client import api_client

            api_client.warmup()
        except Exception:
            pass

    def on_start(self) -> None:
        # Skip the splash wait when a prior session must reauthenticate.
        delay = 0.0 if getattr(self, "_startup_fast_login", False) else None
        self.request_startup_route(delay=delay)

    def request_startup_route(self, delay: float | None = None) -> None:
        if self._startup_complete:
            return
        if self._startup_request_event is not None:
            return
        startup_delay = (
            float(app_config.startup_splash_seconds)
            if delay is None
            else float(delay)
        )
        self._startup_request_event = Clock.schedule_once(self._run_startup_route, startup_delay)

    def _run_startup_route(self, *_args) -> None:
        self._startup_request_event = None
        if self._startup_complete:
            return
        if self.complete_startup():
            return

        self._startup_attempts += 1
        if self._startup_attempts < 4:
            retry_delay = min(0.25 * self._startup_attempts + 0.20, 1.0)
        else:
            if self._startup_attempts == 4:
                logging.error("Startup routing still failing after %s attempts.", self._startup_attempts)
            retry_delay = 1.0
        self.request_startup_route(delay=retry_delay)

    @staticmethod
    def _screen_exists(sm: ScreenManager, screen_name: str) -> bool:
        return any(
            str(getattr(screen, "name", "") or "") == str(screen_name or "")
            for screen in getattr(sm, "screens", [])
        )

    def ensure_screen(self, screen_name: str) -> bool:
        screen_name = str(screen_name or "").strip()
        sm = getattr(self, "root", None)
        if not screen_name or not sm:
            return False
        if self._screen_exists(sm, screen_name):
            return True
        if self._loading_screen_name == screen_name:
            return False

        spec = SCREEN_SPECS.get(screen_name)
        if not spec:
            return False

        module_name, class_name = spec
        self._loading_screen_name = screen_name
        try:
            if screen_name not in self._screen_cache:
                module = import_module(module_name)
                self._screen_cache[screen_name] = getattr(module, class_name)
            
            screen_cls = self._screen_cache[screen_name]
            # Point 1: Fixed race condition. The screen must be added synchronously
            # so that ScreenManager.current can be set immediately in go_to_screen.
            sm.add_widget(screen_cls(name=screen_name))
            return True
        except Exception:
            logger.exception("Failed to load screen %s", screen_name)
            return False
        finally:
            # Clear image cache to free memory on low-end devices
            Cache.remove('kv.image')
            self._loading_screen_name = ""

    def ensure_screens(self, screen_names) -> None:
        for screen_name in screen_names:
            self.ensure_screen(screen_name)

    def go_to_screen(
        self,
        screen_name: str,
        fallback: str = "login",
        transition_style: str | None = None,
    ) -> bool:
        target = str(screen_name or "").strip()
        if not target:
            return False
        if target == "loans" and not self._loan_terms_accepted():
            sm = getattr(self, "root", None)
            current = str(getattr(sm, "current", "") or "").strip() if sm is not None else ""
            owner = sm.get_screen(current) if sm is not None and current and sm.has_screen(current) else None
            if owner is None or getattr(self, "_loan_terms_dialog_pending", False):
                return False

            identity = self._loan_terms_identity()
            self._loan_terms_dialog_pending = True

            def dismiss_terms(*_args):
                self._loan_terms_dialog_pending = False

            def accept_terms():
                self._loan_terms_dialog_pending = False
                self._loan_terms_session_identity = identity
                save_acceptance = getattr(app_storage, "save_loan_terms_acceptance", None)
                if callable(save_acceptance):
                    save_acceptance(identity, LOAN_TERMS_VERSION)
                self.go_to_screen(target, fallback=fallback, transition_style=transition_style)

            show_confirm_dialog(
                owner,
                title="Cyber Cash Loan Terms",
                message=(
                    "Cyber Cash Technologies Ltd. Loan Terms & Conditions (version 2026-11-v2).\n"
                    "Please review and accept before continuing.\n\n"
                    "1. Each loan has a one-time 15% service fee, shown in your repayment preview.\n"
                    "2. Repay the full balance by the due date shown on your loan. If it remains unpaid for 24 hours after that date, a one-time 20% late fee may be added to the original principal.\n"
                    "3. If automatic recovery is enabled, incoming wallet funds may be used toward an open loan.\n"
                    "4. Review the amount, period, fees, and due date before you confirm a request. Only borrow what you can repay.\n\n"
                    "Choose Accept & Continue to confirm that you have read and agree to these terms. You can choose Not Now to return without opening Loans."
                ),
                confirm_label="Accept & Continue",
                cancel_label="Not Now",
                on_confirm=accept_terms,
                on_cancel=dismiss_terms,
            )
            return False
        self._admin_dashboard_entry_authorized = False

        # Centralized Role-Based Access Control (RBAC)
        if target.startswith("admin_") and not self._is_admin_account():
            logger.warning("RBAC Security: Access to restricted screen '%s' denied for non-admin user.", target)
            target = "home" if self.access_token else "login"

        sm = getattr(self, "root", None)
        current = str(getattr(sm, "current", "") or "").strip() if sm is not None else ""
        if target == "admin_dashboard" and current != "home":
            logger.warning("RBAC Security: Admin dashboard can only be opened from the user dashboard.")
            target = "home" if self.access_token else "login"

        if sm and self.ensure_screen(target):
            if target == "admin_dashboard":
                self._admin_dashboard_entry_authorized = True
            previous = str(getattr(sm, "previous_screen", "") or "").strip()
            routed = navigate(
                sm,
                target,
                previous=previous,
                fallback=fallback,
                transition_style=transition_style,
            )
            if not routed:
                self._admin_dashboard_entry_authorized = False
            return routed
        if sm and fallback and self.ensure_screen(fallback):
            previous = str(getattr(sm, "previous_screen", "") or "").strip()
            return navigate(sm, fallback, previous=previous, fallback="", transition_style="fade")
        logger.warning("Navigation failed: target=%s fallback=%s", target, fallback)
        return False

    @staticmethod
    def _loan_terms_identity() -> str:
        user = session.get_user() or {}
        if not isinstance(user, dict):
            return ""
        return str(
            user.get("id")
            or user.get("user_id")
            or user.get("sub")
            or user.get("email")
            or user.get("phone_number")
            or getattr(MDApp.get_running_app(), "access_token", "")
            or ""
        ).strip()

    def _loan_terms_accepted(self) -> bool:
        identity = self._loan_terms_identity()
        get_acceptance = getattr(app_storage, "get_loan_terms_acceptance", None)
        stored_version = get_acceptance(identity) if identity and callable(get_acceptance) else ""
        return bool(
            identity
            and (
                getattr(self, "_loan_terms_session_identity", "") == identity
                or stored_version == LOAN_TERMS_VERSION
            )
        )

    def _is_mobile_runtime(self) -> bool:
        return str(platform or "").strip().lower() in {"android", "ios"}

    def on_privacy_mode(self, _instance, value: bool) -> None:
        save_privacy_mode(value)
        self.set_privacy_mode(value)

    def set_privacy_mode(self, enabled: bool) -> None:
        """
        Implementation of 'Privacy Mode' for Android.
        Uses FLAG_SECURE to hide app content in the Task Switcher (Recent Apps)
        and prevents screen recording/screenshots.
        """
        if platform != "android":
            return

        try:
            from jnius import autoclass

            PythonActivity = autoclass("org.kivy.android.PythonActivity")
            LayoutParams = autoclass("android.view.WindowManager$LayoutParams")
            activity = PythonActivity.mActivity

            def _apply():
                window = activity.getWindow()
                if enabled:
                    window.addFlags(LayoutParams.FLAG_SECURE)
                else:
                    window.clearFlags(LayoutParams.FLAG_SECURE)

            activity.runOnUiThread(_apply)
        except Exception:
            logging.exception("Failed to apply Android Privacy Mode flags")

    def on_pause(self):
        # Stop periodic network work while the UI is hidden and persist the
        # background timestamp so a process restart can enforce the same timeout.
        self.stop_background_services()
        if str(getattr(self, "access_token", "") or "").strip():
            save_app_backgrounded_at(time.time())
        return True

    def on_resume(self):
        paused_at = get_app_backgrounded_at()
        save_app_backgrounded_at(None)
        if (
            str(getattr(self, "access_token", "") or "").strip()
            and background_idle_expired(paused_at, now=time.time())
        ):
            self._expire_background_session()
            return
        if str(getattr(self, "access_token", "") or "").strip():
            self.start_background_services()

    def on_stop(self):
        # Process exit ends an authenticated session. OTP verification has no
        # access token and remains unaffected while the app is open or paused.
        had_authenticated_session = bool(str(getattr(self, "access_token", "") or "").strip())
        if had_authenticated_session:
            self.reset_session_state(clear_wallet_state=False)
            app_storage.save_force_login_next_start(True)
        else:
            self.stop_background_services()
            app_storage.save_force_login_next_start(False)
        save_app_backgrounded_at(None)
        # Keep a marker for authenticated exits so the next launch routes
        # directly to login; clear it for exits from unauthenticated screens.
        save_app_run_marker(had_authenticated_session)

    def _show_session_ended_notice(self, *_args) -> None:
        if self.access_token:
            return
        sm = getattr(self, "root", None)
        if sm is None or not self.ensure_screen("login"):
            return
        try:
            owner = sm.get_screen("login")
            show_message_dialog(
                owner,
                title="Session ended",
                message="Your previous session ended for your security. Sign in again to load your latest account information.",
                close_label="Continue",
            )
        except Exception:
            logger.debug("Could not show session-ended notice", exc_info=True)

    def _expire_background_session(self) -> None:
        if not str(getattr(self, "access_token", "") or "").strip():
            return
        logger.info("Signing out after %s seconds in the background", SESSION_IDLE_TIMEOUT_SECONDS)
        self.reset_session_state(clear_wallet_state=False)
        self.go_to_screen("login", fallback="login", transition_style="fade")
        Clock.schedule_once(self._show_session_ended_notice, 0.1)

    def reset_session_state(self, *, clear_wallet_state: bool = False) -> None:
        self.stop_background_services()
        self._admin_dashboard_entry_authorized = False
        self._last_connectivity_state = None
        self.access_token = ""
        self.pending_momo = ""
        self.user_name = "Cyber Cash User"
        self.is_admin = False
        self.is_agent_active = False
        self.user_role = "user"
        try:
            session.clear_auth()
        except Exception:
            clear_token()
        save_app_backgrounded_at(None)
        try:
            notification_manager.clear()
        except Exception:
            pass
        app_state = getattr(self, "app_state", None)
        if isinstance(app_state, AppState):
            app_state.reset()
        dashboard_controller = getattr(self, "dashboard_controller", None)
        if dashboard_controller is not None:
            try:
                dashboard_controller.state.reset()
            except Exception:
                pass
        if not clear_wallet_state:
            return

        try:
            self.pending_wallet_action = ""
            self.pending_deposit_amount = ""
            self.pending_deposit_autostart = False
            self.wallet_entry_action = ""
        except Exception:
            pass

    def _open_authenticated_start_screen(self, *_args) -> None:
        if self.access_token:
            self.go_to_screen(self.get_authenticated_target(), fallback="login")

    def get_authenticated_target(self) -> str:
        if self._is_admin_account():
            return "home"
        role = str(getattr(self, "user_role", "") or "").strip().lower()
        if bool(getattr(self, "is_agent_active", False)) or role == "agent":
            return "agent_dashboard"
        return "home"

    def _is_admin_account(self) -> bool:
        role = str(getattr(self, "user_role", "") or "").strip().lower()
        return bool(getattr(self, "is_admin", False)) or role in {"admin", "super_admin"}

    def consume_admin_dashboard_entry(self) -> bool:
        """Authorize Admin Dashboard entry only for admins coming from Home.

        The ScreenManager can dispatch on_pre_enter just after a short transition.
        In that window the one-shot flag may already have been consumed or cleared,
        so also validate the recorded navigation source. This keeps the dashboard
        reachable from Home without weakening the admin role check.
        """
        manager = getattr(self, "root", None)
        current = str(getattr(manager, "current", "") or "").strip() if manager else ""
        previous = str(getattr(manager, "previous_screen", "") or "").strip() if manager else ""
        history = list(getattr(manager, "_cybercash_screen_history", []) or []) if manager else []
        came_from_home = previous == "home" or bool(history and str(history[-1] or "").strip() == "home")
        authorized = bool(getattr(self, "_admin_dashboard_entry_authorized", False))
        authorized = authorized or (current == "admin_dashboard" and came_from_home)
        self._admin_dashboard_entry_authorized = False
        return authorized and self._is_admin_account()

    def complete_startup(self, *_args) -> bool:
        sm = getattr(self, "root", None)
        if not sm:
            return False

        target = self.get_authenticated_target() if self.access_token else "login"
        if not self.go_to_screen(target, fallback="login"):
            logger.warning("Startup route to %s is not ready yet; retrying.", target)
            return False

        self._startup_complete = True
        self._startup_attempts = 0

        if not self._warmup_started:
            self._warmup_started = True
            Clock.schedule_once(
                lambda _dt: threading.Thread(target=self._warm_backend, daemon=True).start(),
                0.35,
            )

        if self.access_token:
            self.start_background_services()
        elif getattr(self, "_auto_logout_notice_pending", False):
            self._auto_logout_notice_pending = False
            Clock.schedule_once(self._show_session_ended_notice, 0.1)
        return True

    def _ensure_background_runtime(self) -> None:
        if not hasattr(self, "_background_events"):
            self._background_events = {}
        if not hasattr(self, "_background_busy"):
            self._background_busy = set()
        if not hasattr(self, "_background_lock"):
            self._background_lock = threading.RLock()
        if not hasattr(self, "_last_connectivity_state"):
            self._last_connectivity_state = None
        if not hasattr(self, "network_manager"):
            self.network_manager = NetworkManager()
        if not hasattr(self, "notification_controller"):
            self.notification_controller = NotificationController()
        if not hasattr(self, "_notification_seen_ids"):
            try:
                cached_notifications = self.notification_controller.load_cached_notifications()
            except Exception:
                cached_notifications = []
            self._notification_seen_ids = self._notification_ids(cached_notifications)
            self._notification_baseline_ready = bool(self._notification_seen_ids)

    @staticmethod
    def _notification_ids(items) -> set[str]:
        return {
            str(item.get("id") or item.get("notification_id") or "").strip()
            for item in (items or [])
            if isinstance(item, dict) and str(item.get("id") or item.get("notification_id") or "").strip()
        }

    def _deliver_notification_reminder(self, item: dict) -> None:
        sm = getattr(self, "root", None)
        current = getattr(sm, "current_screen", None) if sm is not None else None
        if current is None:
            return
        screen_name = str(getattr(current, "name", "") or "")
        if screen_name == "notifications":
            return
        title = str(item.get("title") or "Account update").strip()[:120]
        message = str(item.get("message") or "You have a new account update.").strip()[:700]
        def open_notifications():
            self.go_to_screen("notifications", fallback=screen_name or "home", transition_style="fade")
        if screen_name in {"home", "agent_dashboard"}:
            show_message_dialog(
                current,
                title="CYBER CASH",
                message=f"{title}\n\n{message}",
                close_label="View notifications",
                on_close=open_notifications,
            )
            return
        if show_device_notification(str(item.get("id") or title), title=title, message="You have a new account update. Open CYBER CASH to view it."):
            return
        show_message_dialog(
            current,
            title="CYBER CASH",
            message=f"{title}\n\n{message}",
            close_label="View notifications",
            on_close=open_notifications,
        )

    def _bind_global_event_handlers(self) -> None:
        if getattr(self, "_global_event_handlers_bound", False):
            return
        bus = getattr(self, "event_bus", None)
        subscribe = getattr(bus, "subscribe", None)
        if not callable(subscribe):
            return
        subscribe("WalletUpdated", self._handle_wallet_event)
        subscribe("TransactionCreated", self._handle_transaction_event)
        subscribe("NotificationCreated", self._handle_notification_event)
        subscribe("NotificationsUpdated", self._handle_notifications_event)
        self._global_event_handlers_bound = True

    def _merge_dashboard_event(self, event_name: str, payload=None) -> None:
        controller = getattr(self, "dashboard_controller", None)
        if controller is None:
            return
        app_state = getattr(self, "app_state", None)
        if isinstance(app_state, AppState):
            try:
                snapshot = dict(getattr(app_state, "dashboard", {}) or {})
                if snapshot:
                    controller.state.apply(
                        snapshot,
                        source=snapshot.get("source"),
                        online=snapshot.get("online"),
                        loading=snapshot.get("loading"),
                    )
            except Exception:
                pass
        try:
            controller.merge_event_update(event_name, payload)
        except Exception:
            logger.exception("Failed to merge dashboard event: %s", event_name)

    def _handle_wallet_event(self, payload=None) -> None:
        self._merge_dashboard_event("WalletUpdated", payload)

    def _handle_transaction_event(self, payload=None) -> None:
        self._merge_dashboard_event("TransactionCreated", payload)

    def _handle_notification_event(self, payload=None) -> None:
        self._merge_dashboard_event("NotificationCreated", payload)

    def _handle_notifications_event(self, payload=None) -> None:
        self._merge_dashboard_event("NotificationsUpdated", payload)

    def _cancel_background_service(self, name: str) -> None:
        event = getattr(self, "_background_events", {}).pop(name, None)
        if event is not None:
            try:
                event.cancel()
            except Exception:
                pass

    def stop_background_services(self) -> None:
        self._ensure_background_runtime()
        for name in list(getattr(self, "_background_events", {}).keys()):
            self._cancel_background_service(name)
        with self._background_lock:
            self._background_busy.clear()

    def _schedule_background_service(self, name: str, worker, *, interval: float, initial_delay: float = 0.0) -> None:
        self._ensure_background_runtime()
        self._cancel_background_service(name)

        def launch(*_args):
            if not str(getattr(self, "access_token", "") or "").strip():
                return
            with self._background_lock:
                if name in self._background_busy:
                    return
                self._background_busy.add(name)

            def _run():
                try:
                    worker()
                except Exception:
                    logger.exception("Background task failed: %s", name)
                finally:
                    with self._background_lock:
                        self._background_busy.discard(name)

            threading.Thread(target=_run, daemon=True).start()

        if initial_delay >= 0:
            Clock.schedule_once(lambda _dt: launch(), initial_delay)
        self._background_events[name] = Clock.schedule_interval(lambda _dt: launch(), interval)

    def start_background_services(self) -> None:
        self._ensure_background_runtime()
        if not str(getattr(self, "access_token", "") or "").strip():
            return
        self._schedule_background_service("connectivity", self._probe_connectivity_worker, interval=120.0, initial_delay=8.0)
        self._schedule_background_service("notifications", self._sync_notifications_worker, interval=60.0, initial_delay=5.0)
        self._schedule_background_service("session", self._refresh_session_worker, interval=300.0, initial_delay=20.0)

    def _apply_connectivity_state(self, online: bool, error: str = "") -> None:
        self._ensure_background_runtime()
        previous = self._last_connectivity_state
        self._last_connectivity_state = bool(online)
        self.app_state.set_online(online)
        if previous is None or previous == bool(online):
            return
        if online:
            logger.info("Connectivity restored")
        else:
            logger.warning("Network Timeout")
        try:
            self.event_bus.publish("ConnectivityChanged", {"online": bool(online), "error": str(error or "")})
        except Exception:
            pass

    def _probe_connectivity_worker(self) -> None:
        self._ensure_background_runtime()
        online = False
        error = ""
        try:
            online = bool(self.network_manager.probe())
            error = str(self.network_manager.last_error or "")
        except Exception as exc:
            online = False
            error = str(exc or "")
        Clock.schedule_once(lambda _dt, o=online, e=error: self._apply_connectivity_state(o, e))

    def _sync_notifications_worker(self) -> None:
        self._ensure_background_runtime()
        if not str(getattr(self, "access_token", "") or "").strip():
            return
        try:
            items = self.notification_controller.load_notifications()
        except Exception as exc:
            logger.warning("Notification sync failed: %s", exc)
            try:
                items = self.notification_controller.load_cached_notifications()
            except Exception:
                items = []
        Clock.schedule_once(lambda _dt, rows=items: self._apply_notification_sync(rows))

    def _apply_notification_sync(self, rows) -> None:
        items = [item for item in (rows or []) if isinstance(item, dict)]
        current_ids = self._notification_ids(items)
        seen_ids = getattr(self, "_notification_seen_ids", set())
        is_baseline_ready = bool(getattr(self, "_notification_baseline_ready", False))
        new_unread = [
            item for item in items
            if not bool(item.get("is_read", False))
            and str(item.get("id") or item.get("notification_id") or "").strip()
            and str(item.get("id") or item.get("notification_id") or "").strip() not in seen_ids
        ] if is_baseline_ready else []
        self._notification_seen_ids = current_ids
        self._notification_baseline_ready = True
        self.notification_manager.update(items)
        try:
            self.app_state.set_notifications(items)
        except Exception:
            pass
        try:
            self.event_bus.publish("NotificationsUpdated", items)
        except Exception:
            pass
        if new_unread:
            self._deliver_notification_reminder(new_unread[0])

    def _refresh_session_worker(self) -> None:
        token = str(getattr(self, "access_token", "") or "").strip()
        if not token:
            return
        try:
            result = api_client.request(
                "GET",
                "/auth/me",
                headers={"Authorization": f"Bearer {token}"},
                timeout=FAST_TIMEOUT,
                failover=False,
            )
        except Exception:
            logger.warning("Wallet Refresh Failed")
            return

        status_code = int(result.get("status_code", 0) or 0)
        data = result.get("data", {})
        if status_code in {401, 403}:
            Clock.schedule_once(lambda _dt: self._handle_expired_session())
            return
        if isinstance(data, dict):
            Clock.schedule_once(lambda _dt, payload=data: self._apply_session_refresh(payload))

    def _apply_session_refresh(self, payload: dict) -> None:
        if not isinstance(payload, dict):
            return
        user_payload = dict(payload or {})
        name = str(
            user_payload.get("name")
            or user_payload.get("full_name")
            or user_payload.get("first_name")
            or self.user_name
            or ""
        ).strip()
        if name:
            self.user_name = name
        try:
            self.app_state.set_user(user_payload)
        except Exception:
            pass
        session_manager = getattr(self, "session_manager", None)
        if session_manager is not None:
            try:
                session_manager.set_user(user_payload)
            except Exception:
                pass

    def _handle_expired_session(self) -> None:
        logger.warning("Wallet Refresh Failed")
        self.reset_session_state(clear_wallet_state=False)
        self.go_to_screen("login")

    def build(self):
        self.theme_cls.theme_style = "Dark"
        register_font_style_aliases(self.theme_cls.font_styles)
        # This KivyMD build errors on "Amber"; the app's gold styling comes from CyberTheme.
        self.theme_cls.primary_palette = "Green"
        self.app_state = AppState()
        self.session_manager = session
        self.event_bus = EventBus()
        self.dashboard_controller = HomeController()
        self.notification_manager = notification_manager
        self.pending_momo = ""
        # Persisted auth is not restored after an unclean process exit (for
        # example, a force close). Remember Me stores only the account hint, so
        # the user can sign in again without retaining their PIN.
        previous_run_marker = get_app_run_marker()
        backgrounded_at = get_app_backgrounded_at()
        forced_login = app_storage.get_force_login_next_start()
        startup_requires_login = bool(forced_login) or login_required_after_restart(
            previous_run_marker,
            backgrounded_at,
            now=time.time(),
        )
        self._startup_fast_login = startup_requires_login
        self._auto_logout_notice_pending = bool(startup_requires_login and get_token())
        if startup_requires_login:
            self.session_manager.clear_auth()
        app_storage.save_force_login_next_start(False)
        save_app_run_marker(True)
        save_app_backgrounded_at(None)
        snapshot = self.session_manager.restore()
        self.access_token = snapshot.access_token
        self.wallet_entry_action = ""
        self.pending_wallet_action = ""
        self.pending_deposit_amount = ""
        self.pending_deposit_autostart = False
        self._background_events = {}
        self._background_busy = set()
        self._background_lock = threading.RLock()
        self._last_connectivity_state = None
        self.network_manager = NetworkManager()
        self.notification_controller = NotificationController()
        self._global_event_handlers_bound = False
        self.theme_mode = "Dark"
        self.gold = list(CyberTheme.GOLD)
        self.emerald = list(CyberTheme.EMERALD)
        self.dark_bg = list(CyberTheme.DARK_BG)
        self.card_bg = list(CyberTheme.CARD_BG)
        self.success = list(CyberTheme.SUCCESS)
        self.error = list(CyberTheme.ERROR)
        self.btc = list(CyberTheme.BTC)
        self._startup_complete = False
        self._startup_attempts = 0
        self._startup_request_event = None
        self._admin_dashboard_entry_authorized = False
        self.app_state.set_screen("splash", "")

        # Load and apply initial Privacy Mode state
        self.privacy_mode = snapshot.privacy_mode
        snapshot_user = snapshot.user if isinstance(snapshot.user, dict) else {}
        if snapshot_user:
            snapshot_role = str(snapshot_user.get("role") or "").strip().lower()
            snapshot_is_admin = bool(snapshot_user.get("is_admin") or snapshot_role in {"admin", "super_admin"})
            snapshot_is_agent = bool(
                snapshot_user.get("is_agent")
                or snapshot_user.get("agent_active")
                or snapshot_role == "agent"
            )
            try:
                self.app_state.set_user(snapshot_user)
            except Exception:
                pass
            self.user_name = str(
                snapshot_user.get("name")
                or snapshot_user.get("full_name")
                or snapshot_user.get("first_name")
                or self.user_name
                or ""
            ).strip() or self.user_name
            self.is_admin = snapshot_is_admin
            self.is_agent_active = snapshot_is_agent
            self.user_role = snapshot_role or ("admin" if snapshot_is_admin else "agent" if snapshot_is_agent else "user")
        self.set_privacy_mode(self.privacy_mode)

        self.theme_manager = ThemeManager(self)
        self.theme_manager.apply(self.theme_mode, animate=False)
        self._bind_global_event_handlers()

        sm = AppScreenManager()
        sm.add_widget(SplashScreen(name="splash"))
        sm.current = "splash"

        return sm
