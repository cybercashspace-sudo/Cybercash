import os
import threading
import logging
import time
from importlib import import_module
from pathlib import Path
from datetime import datetime, timezone

from core.bootstrap import ensure_runtime_bootstrap

ensure_runtime_bootstrap(Path(__file__).resolve().parent)

# Performance Tuning for Low-End Devices
from kivy.config import Config
Config.set('graphics', 'max_fps', '40')  # Balance between smoothness and battery
Config.set('graphics', 'multisamples', '0') # Disable anti-aliasing to save GPU cycles

# Android 14+ can emit noisy SDL HID receiver errors while probing gamepads.
os.environ.setdefault("SDL_JOYSTICK_HIDAPI", "0")
os.environ.setdefault("SDL_HINT_JOYSTICK_HIDAPI", "0")

from kivy.clock import Clock
from kivy.core.window import Window
from kivy.properties import BooleanProperty, ColorProperty, StringProperty
from kivy.uix.screenmanager import FadeTransition, ScreenManager
from kivymd.app import MDApp

from kivy.utils import platform

from core.silent_touch import install_silent_touch
from core.config import config as app_config
from core.logger import get_logger
from core.session import session
from core.event_bus import EventBus
from core.navigation import navigate, navigate_back
from core.popup_manager import show_confirm_dialog, show_message_dialog
import storage as app_storage
from core.session_lifecycle import background_idle_expired, login_required_after_restart
from core.app_updates import installed_app_version, open_external_url, release_is_newer
from components.christmas_snow import ChristmasSnowOverlay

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
LOAN_TERMS_VERSION = "2026-12-v5"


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

from screens.splash_screen import SplashScreen
from storage import (
    get_token,
    clear_token,
    get_privacy_mode,
    save_privacy_mode,
)
from theme import CyberTheme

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
    "agent_cash_deposit": ("features.agent.agent_service_forms", "AgentCashDepositScreen"),
    "agent_cash_withdrawal": ("features.agent.agent_service_forms", "AgentCashWithdrawalScreen"),
    "airtime_2_cash": ("screens.airtime_cash", "AirtimeCashScreen"),
    "loans": ("screens.loans", "LoanScreen"),
    "investments": ("screens.investments", "InvestmentScreen"),
    "escrow": ("screens.escrow", "EscrowScreen"),
    "virtual_card": ("screens.cards", "VirtualCardScreen"),
    "btc": ("features.bitcoin.bitcoin_screen", "BitcoinScreen"),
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
    "admin_escrow_disputes": ("screens.admin_escrow_disputes", "AdminEscrowDisputesScreen"),
    "admin_fraud_alerts": ("screens.admin_fraud_alerts", "AdminFraudAlertsScreen"),
}

# A screen class must have only one ScreenManager entry. Keep old route names as
# aliases to the first registered name instead of constructing a second screen.
_screen_names_by_spec = {}
SCREEN_ALIASES = {}
for _screen_name, _screen_spec in SCREEN_SPECS.items():
    _canonical_name = _screen_names_by_spec.setdefault(_screen_spec, _screen_name)
    if _canonical_name != _screen_name:
        SCREEN_ALIASES[_screen_name] = _canonical_name
SCREEN_ALIASES.setdefault("bitcoin", "btc")


def canonical_screen_name(screen_name: str) -> str:
    name = str(screen_name or "").strip()
    # Resolve chained aliases defensively while keeping malformed cycles bounded.
    for _ in range(len(SCREEN_ALIASES) + 1):
        canonical = SCREEN_ALIASES.get(name)
        if not canonical or canonical == name:
            break
        name = canonical
    return name

class AppScreenManager(ScreenManager):
    previous_screen = StringProperty("")
    _last_screen = ""

    def __init__(self, **kwargs):
        # Ghana is UTC year-round. Keep the seasonal effect local and time-gated.
        now_utc = datetime.now(timezone.utc)
        season_start = datetime(2026, 12, 19, 0, 0, tzinfo=timezone.utc)
        season_end = datetime(2027, 1, 1, 0, 0, tzinfo=timezone.utc)
        self._christmas_startup_active = season_start <= now_utc < season_end
        self._christmas_snow_overlay = None
        kwargs.setdefault("transition", FadeTransition(duration=0.12))
        super().__init__(**kwargs)

    def _clear_christmas_snow(self) -> None:
        overlay = self._christmas_snow_overlay
        self._christmas_snow_overlay = None
        if overlay is not None and overlay.parent is not None:
            overlay.parent.remove_widget(overlay)

    def _show_christmas_snow(self, screen_name: str) -> None:
        if not self._christmas_startup_active:
            return
        screen_name = str(screen_name or "").strip()
        if not screen_name or not super().has_screen(screen_name):
            return
        self._clear_christmas_snow()
        screen = super().get_screen(screen_name)
        overlay = ChristmasSnowOverlay(duration=5.0)
        self._christmas_snow_overlay = overlay
        screen.add_widget(overlay)

    def _handle_christmas_screen(self, screen_name: str) -> None:
        if not self._christmas_startup_active:
            return
        if screen_name in {"home", "agent_dashboard"}:
            # Give the destination dashboard its own two-second celebration.
            self._show_christmas_snow(screen_name)
            self._christmas_startup_active = False
            return
        self._show_christmas_snow(screen_name)

    def has_screen(self, name):
        name = canonical_screen_name(name)
        if super().has_screen(name):
            return True
        app = MDApp.get_running_app()
        ensure_screen = getattr(app, "ensure_screen", None)
        return bool(ensure_screen and ensure_screen(str(name or "")))

    def get_screen(self, name):
        return super().get_screen(canonical_screen_name(name))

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
        self._handle_christmas_screen(current)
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

    def __init__(self, **kwargs):
        super().__init__(**kwargs)
        self._close_request_bound = False
        self._back_key_bound = False
        self._exit_dialog_open = False
        self._exit_confirmed = False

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
        # Bind each close path once, independently, so partial failures never duplicate handlers.
        if not self._close_request_bound:
            try:
                Window.bind(on_request_close=self._handle_request_close)
                self._close_request_bound = True
            except Exception:
                logger.exception("Could not bind the app close handler")
        if not self._back_key_bound:
            try:
                Window.bind(on_keyboard=self._handle_keyboard_back)
                self._back_key_bound = True
            except Exception:
                logger.exception("Could not bind the app Back-key handler")
        # Kick off startup routing only after the first frame has been scheduled.
        self.request_startup_route()

    def _handle_keyboard_back(self, _window, key, *_args) -> bool:
        """Use Android/desktop Back for popup or screen history before asking to exit."""
        try:
            if int(key) != 27:
                return False
        except (TypeError, ValueError):
            return False

        root = getattr(self, "root", None)
        current = getattr(root, "current_screen", None) if root is not None else None
        if current is not None:
            try:
                if navigate_back(current):
                    return True
            except Exception:
                logger.exception("Back navigation failed; showing the exit confirmation")
        return self._handle_request_close(source="keyboard")

    def _handle_request_close(self, *_args, **_kwargs) -> bool:
        """Ask before exiting and preserve any screen dialog already in progress."""
        if self._exit_confirmed:
            return False

        root = getattr(self, "root", None)
        current = getattr(root, "current_screen", None) if root is not None else None
        if current is None:
            # During startup/teardown there may be no safe screen to host a dialog.
            return False

        if self._exit_dialog_open:
            return True

        # The first back press closes the active modal. A second press asks to exit.
        active_dialog = getattr(current, "_active_dialog", None)
        if active_dialog is not None:
            try:
                active_dialog.dismiss()
            except Exception:
                logger.debug("Could not dismiss the active dialog on back", exc_info=True)
            return True

        self._exit_dialog_open = True

        def cancel_exit() -> None:
            self._exit_dialog_open = False

        def confirm_exit() -> None:
            self._exit_dialog_open = False
            self._exit_confirmed = True
            self.stop()

        try:
            show_confirm_dialog(
                current,
                title="Exit CYBER CASH?",
                message="Are you sure you want to close the app?",
                on_confirm=confirm_exit,
                confirm_label="Exit app",
                cancel_label="Stay",
                on_cancel=cancel_exit,
            )
        except Exception:
            self._exit_dialog_open = False
            logger.exception("Could not show the app exit confirmation")
            return False
        return True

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
        screen_name = canonical_screen_name(screen_name)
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
            self._loading_screen_name = ""

    def ensure_screens(self, screen_names) -> None:
        loaded = set()
        for screen_name in screen_names:
            canonical_name = canonical_screen_name(screen_name)
            if canonical_name and canonical_name not in loaded:
                self.ensure_screen(canonical_name)
                loaded.add(canonical_name)

    def go_to_screen(
        self,
        screen_name: str,
        fallback: str = "login",
        transition_style: str | None = None,
    ) -> bool:
        target = canonical_screen_name(screen_name)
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
                    "Cyber Cash Technologies Ltd. Loan Terms & Agreements (version 2026-12-v5).\n\n"
                    "Please read this before using Loans. These terms explain how the wallet loan shown in Cyber Cash works. They do not replace the specific offer displayed for your request.\n\n"
                    "1. Eligibility and limit: Loan access, your maximum amount, and available repayment periods depend on the current loan policy and your account information. An eligibility result or limit is not a promise of credit. A loan is confirmed only when the app reports a successful disbursement and shows it as active. You cannot start another loan while you have an active loan or a request already being processed.\n\n"
                    "2. Amount and service fee: Before you submit, review the principal, selected term, service-fee rate, fee amount, and total repayment in the on-screen preview. The current service fee is 15% for 30 days, prorated by the selected number of days (principal x 15% x days / 30). The fee is a one-time charge for the selected term and is not compounded. This loan flow does not add an insurance charge or an early-repayment penalty.\n\n"
                    "3. Disbursement and due date: If your request succeeds, the principal is credited to your Cyber Cash wallet and the loan balance includes the principal and scheduled service fee. Repay by the due date calculated from the successful disbursement and shown in your active loan details. Check that record after disbursement. If the amount, fee, total, or due date is missing or does not match your offer, contact Support before making another request.\n\n"
                    "4. Repayment: While the loan is on schedule, you may make a partial payment or repay the full outstanding balance from your wallet. Repayments are applied to outstanding fees first and then to principal. A payment reduces the loan balance; it does not create a new fee. Keep enough funds available to meet the due date.\n\n"
                    "5. Automatic repayment: When supported wallet funds are credited, the service may automatically apply available funds to an open loan, up to the amount still owed. For active Agents, a configured portion of earned commissions may also be applied to repayment. These deductions are repayments, not additional charges. They stop when the loan is fully repaid.\n\n"
                    "6. Late repayment: A balance remaining after the due date is overdue, and manual repayment may be unavailable while it is overdue. Automatic recovery can continue from eligible wallet credits. If any balance remains unpaid 24 hours after the due date, a one-time late fee equal to 20% of the original principal is added. This late fee is not compounded. The fee and updated balance will appear in your loan details.\n\n"
                    "7. Account records and help: Check your active loan and transaction history for disbursements, repayments, fees, and the remaining balance. If you believe a record is wrong or need help, use Settings > Help & Support and include your loan reference. Never send your PIN or one-time code to Support.\n\n"
                    "By selecting Accept & Continue, you confirm that you have read and agree to these general loan terms. Before submitting a specific request, review its amount, term, fee, and total due in the preview. The exact due date is set at disbursement and shown in Active Loan details; check it immediately after a successful request. Select Not Now to leave without opening Loans."
                ),
                message_is_static_document=True,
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

    def set_privacy_mode(self, _enabled: bool) -> None:
        """Allow Android screenshots and screen recordings.

        Keep the user's Privacy Mode preference for other UI behavior, but never
        set FLAG_SECURE because it blocks capture and recording for the whole app.
        """
        if platform != "android":
            return

        try:
            from jnius import autoclass

            PythonActivity = autoclass("org.kivy.android.PythonActivity")
            LayoutParams = autoclass("android.view.WindowManager$LayoutParams")
            activity = PythonActivity.mActivity

            def _allow_capture():
                activity.getWindow().clearFlags(LayoutParams.FLAG_SECURE)

            activity.runOnUiThread(_allow_capture)
        except Exception:
            logging.exception("Failed to allow Android screen capture")

    def on_pause(self):
        app_storage.save_app_backgrounded_at(time.time())
        return True

    def on_resume(self):
        paused_at = app_storage.get_app_backgrounded_at()
        app_storage.save_app_backgrounded_at(None)
        if str(getattr(self, "access_token", "") or "").strip() and background_idle_expired(paused_at):
            self._expire_background_session()
        # Check the public release record when the app returns to foreground so
        # newly published updates reach active users without waiting for the timer.
        try:
            Thread(target=self._check_app_update_worker, daemon=True).start()
        except Exception:
            logger.debug("Could not start foreground app update check", exc_info=True)

    def _expire_background_session(self) -> None:
        self.reset_session_state(clear_wallet_state=False)
        self.go_to_screen("login")
        current = getattr(getattr(self, "root", None), "current_screen", None)
        if current is not None:
            show_message_dialog(
                current,
                title="Session ended",
                message="You were signed out after being away for 5 minutes. Sign in to continue.",
                close_label="Sign in",
            )

    def on_request_close(self, **kwargs):
        """Use Android/system Back to dismiss overlays before leaving the app."""
        manager = getattr(self, "root", None)
        current_screen = getattr(manager, "current_screen", None) if manager is not None else None
        if current_screen is not None and navigate_back(current_screen):
            return True
        return False

    def on_stop(self) -> None:
        if str(getattr(self, "access_token", "") or "").strip():
            app_storage.save_force_login_next_start(True)
            self.reset_session_state(clear_wallet_state=False)
        app_storage.save_app_run_marker(False)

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
            auth_cleared = session.clear_auth() is True
        except Exception:
            auth_cleared = False
        if not auth_cleared:
            # The process is signed out already; keep a durable guard so a
            # stale encrypted token cannot silently restore after restart.
            app_storage.save_force_login_next_start(True)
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
        authorized = bool(getattr(self, "_admin_dashboard_entry_authorized", False))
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
                cached = self.notification_controller.load_cached_notifications()
            except Exception:
                cached = []
            self._notification_seen_ids = self._notification_ids(cached)
            self._notification_baseline_ready = bool(self._notification_seen_ids)

    @staticmethod
    def _notification_ids(items) -> set[str]:
        return {
            str(item.get("id") or item.get("notification_id") or "").strip()
            for item in (items or [])
            if isinstance(item, dict) and str(item.get("id") or item.get("notification_id") or "").strip()
        }

    def _deliver_notification_reminder(self, item: dict) -> None:
        screen_manager = getattr(self, "root", None)
        screen = getattr(screen_manager, "current_screen", None) if screen_manager is not None else None
        if screen is None or str(getattr(screen, "name", "")) == "notifications":
            return
        title = str(item.get("title") or "Account update").strip()[:120]
        message = str(item.get("message") or "You have a new account update.").strip()[:700]
        def open_notifications():
            self.go_to_screen("notifications", fallback=str(getattr(screen, "name", "") or "home"), transition_style="fade")
        if str(getattr(screen, "name", "")) in {"home", "agent_dashboard"}:
            show_message_dialog(screen, title="CYBER CASH", message=f"{title}\n\n{message}", close_label="View notifications", on_close=open_notifications)
            return
        try:
            from core.device_notifications import show_device_notification
            if show_device_notification(str(item.get("id") or title), title=title, message="You have a new account update. Open CYBER CASH to view it."):
                return
        except Exception:
            pass
        show_message_dialog(screen, title="CYBER CASH", message=f"{title}\n\n{message}", close_label="View notifications", on_close=open_notifications)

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
        if not getattr(self, "_notification_permission_prompted", False):
            self._notification_permission_prompted = True
            def request_notification_permission(_dt):
                try:
                    from core.permissions import PermissionManager
                    PermissionManager().request_notifications()
                except Exception as exc:
                    logger.debug("Notification permission request unavailable (%s)", type(exc).__name__)
            Clock.schedule_once(request_notification_permission, 0)
        self._schedule_background_service("connectivity", self._probe_connectivity_worker, interval=45.0, initial_delay=5.0)
        self._schedule_background_service("notifications", self._sync_notifications_worker, interval=60.0, initial_delay=10.0)
        self._schedule_background_service("session", self._refresh_session_worker, interval=300.0, initial_delay=20.0)
        self._schedule_background_service("app_updates", self._check_app_update_worker, interval=1800.0, initial_delay=15.0)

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
        token = str(getattr(self, "access_token", "") or "").strip()
        if not token:
            return
        try:
            from core.push_registration import register_push_token
            user_state = getattr(getattr(self, "app_state", None), "user", {})
            user_id = None
            if isinstance(user_state, dict):
                user_id = user_state.get("id") or user_state.get("user_id")
            register_push_token(lambda path, payload: api_client.request(
                "POST", path, payload=payload,
                headers={"Authorization": f"Bearer {token}"},
                timeout=FAST_TIMEOUT, failover=False,
            ), user_id=user_id)
        except Exception:
            pass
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
        baseline_ready = bool(getattr(self, "_notification_baseline_ready", False))
        new_unread = [
            item for item in items
            if not bool(item.get("is_read", False))
            and str(item.get("id") or item.get("notification_id") or "").strip()
            and str(item.get("id") or item.get("notification_id") or "").strip() not in seen_ids
        ] if baseline_ready else []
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

    def _check_app_update_worker(self) -> None:
        try:
            version, build_number = installed_app_version()
            result = api_client.request(
                "GET",
                "/app-updates/latest",
                params={"version": version, "build_number": build_number},
                timeout=FAST_TIMEOUT,
                failover=False,
            )
            payload = result.get("data", {}) if isinstance(result, dict) else {}
            status_code = int(result.get("status_code", 0) or 0) if isinstance(result, dict) else 0
            if status_code < 400 and isinstance(payload, dict) and payload.get("available"):
                Clock.schedule_once(lambda _dt, release=dict(payload): self._show_app_update(release))
        except Exception:
            logger.debug("App update check unavailable", exc_info=True)

    def _show_app_update(self, release: dict) -> None:
        version = str(release.get("version") or "").strip()
        apk_url = str(release.get("apk_url") or "").strip()
        try:
            build_number = int(release.get("build_number") or 0)
        except (TypeError, ValueError):
            return
        installed_version, installed_build = installed_app_version()
        if (
            not version
            or not apk_url
            or not release_is_newer(version, build_number, installed_version, installed_build)
        ):
            return

        notice_key = f"{version}:{build_number}"
        if getattr(self, "_update_prompted_release", "") == notice_key:
            return
        try:
            if app_storage.get_last_app_update_notice() == notice_key:
                self._update_prompted_release = notice_key
                return
        except Exception:
            logger.debug("Could not read saved app update notice", exc_info=True)

        screen_manager = getattr(self, "root", None)
        screen = getattr(screen_manager, "current_screen", None) if screen_manager is not None else None
        if screen is None or str(getattr(screen, "name", "")) == "splash":
            Clock.schedule_once(lambda _dt, data=dict(release): self._show_app_update(data), 2.0)
            return

        self._update_prompted_release = notice_key
        try:
            app_storage.save_last_app_update_notice(notice_key)
        except Exception:
            logger.debug("Could not save app update notice", exc_info=True)
        notes = str(release.get("release_notes") or "").strip()
        message = f"Version {version} is ready to download.\n\n{notes}" if notes else f"Version {version} is ready to download."
        show_message_dialog(
            screen,
            title="CYBER CASH update available",
            message=message,
            close_label="Download update",
            on_close=lambda: open_external_url(apk_url),
        )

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
        previous_run_marker = app_storage.get_app_run_marker()
        backgrounded_at = app_storage.get_app_backgrounded_at()
        startup_requires_login = bool(app_storage.get_force_login_next_start()) or login_required_after_restart(
            previous_run_marker, backgrounded_at, now=time.time()
        )
        auth_clear_succeeded = True
        if startup_requires_login:
            auth_clear_succeeded = self.session_manager.clear_auth() is True
        # Preserve the startup guard when secure deletion fails so the next
        # launch retries it. Never restore a saved token into this process
        # after startup has already decided a fresh sign-in is required.
        app_storage.save_force_login_next_start(not auth_clear_succeeded)
        app_storage.save_app_backgrounded_at(None)
        app_storage.save_app_run_marker(True)
        snapshot = self.session_manager.restore()
        if startup_requires_login:
            snapshot.access_token = ""
            snapshot.refresh_token = ""
            snapshot.expires_at = None
            snapshot.user = None
            self.session_manager.token = ""
            self.session_manager.refresh_token = ""
            self.session_manager.expires_at = None
            self.session_manager.user = None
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

