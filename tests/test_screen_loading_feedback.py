import threading

from core.responsive_screen import ResponsiveScreen


class _Popup:
    def __init__(self):
        self.active_values = []

    def set_active(self, active):
        self.active_values.append(bool(active))


class _Manager:
    def __init__(self, screen):
        self.current_screen = screen


class _ScreenHarness:
    def __init__(self, **flags):
        self.screen_loading = False
        self._request_activity_count = 0
        self._request_activity_lock = threading.RLock()
        self._branded_loading_popup = _Popup()
        self.manager = _Manager(self)
        for name, value in flags.items():
            setattr(self, name, value)

    _REQUEST_BUSY_PROPERTIES = ResponsiveScreen._REQUEST_BUSY_PROPERTIES
    _is_screen_active = ResponsiveScreen._is_screen_active
    _sync_request_activity = ResponsiveScreen._sync_request_activity
    _poll_request_activity = ResponsiveScreen._poll_request_activity


def test_legacy_plain_loading_flags_open_shared_cyber_cash_spinner():
    screen = _ScreenHarness(_api_keys_busy=True)

    screen._sync_request_activity()

    assert screen.screen_loading is True
    assert screen._branded_loading_popup.active_values == [True]


def test_spinner_closes_when_plain_loading_flag_clears():
    screen = _ScreenHarness(_purchase_in_flight=True)
    screen._sync_request_activity()
    screen._purchase_in_flight = False

    screen._sync_request_activity()

    assert screen.screen_loading is False
    assert screen._branded_loading_popup.active_values == [True, False]


def test_loading_poll_stops_after_screen_is_no_longer_visible():
    screen = _ScreenHarness(loading=True)
    screen.manager.current_screen = None

    assert ResponsiveScreen._poll_request_activity(screen) is False


def test_non_action_backend_screens_use_shared_loading_base():
    from features.agent.agent_transactions import AgentTransactionsScreen
    from features.airtime_data.airtime_screen import AirtimeScreen
    from features.airtime_data.data_screen import DataScreen
    from features.investment.investment_screen import InvestmentScreen
    from features.loans.loan_screen import LoanScreen
    from features.loans.repayment_screen import RepaymentScreen
    from features.notifications.notification_screen import NotificationScreen
    from features.transactions.transaction_screen import TransactionScreen
    from screens.dashboard import DashboardScreen

    screens = (
        AgentTransactionsScreen, AirtimeScreen, DataScreen, InvestmentScreen,
        LoanScreen, RepaymentScreen, NotificationScreen, TransactionScreen,
        DashboardScreen,
    )
    assert all(issubclass(screen, ResponsiveScreen) for screen in screens)

