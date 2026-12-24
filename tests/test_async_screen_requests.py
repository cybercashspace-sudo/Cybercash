from pathlib import Path


def _method_source(path: str, method_name: str) -> str:
    source = Path(path).read_text(encoding="utf-8")
    start = source.index(f"    def {method_name}(")
    end = source.find("\n    def ", start + 5)
    if end < 0:
        end = len(source)
    return source[start:end]


def test_shared_async_request_dispatches_network_work_and_ui_callback():
    source = _method_source("core/screen_actions.py", "_request_async")
    assert "submit_background(worker)" in source
    assert "self._request(" in source
    assert "Clock.schedule_once" in source


def test_refresh_and_purchase_paths_do_not_call_request_synchronously():
    paths = {
        "screens/transactions.py": ("load_transactions",),
        "screens/data_bundle.py": ("load_catalog", "purchase_bundle"),
        "screens/airtime.py": ("purchase_airtime",),
    }
    for path, methods in paths.items():
        for method in methods:
            source = _method_source(path, method)
            async_dispatch = (
                "self._submit_purchase_request_async("
                if method == "purchase_bundle"
                else "self._request_async("
            )
            assert async_dispatch in source, f"{path}:{method} must dispatch requests off the UI thread"
            assert "self._request(" not in source, f"{path}:{method} must not block the UI thread"


def test_pay_bill_submission_uses_authenticated_idempotent_manual_order_api():
    source = _method_source("screens/pay_bills.py", "submit_bill_payment")
    assert '"/api/bills/orders"' in source
    assert '"Idempotency-Key"' in source
    assert "self._request_async(" in source
    assert "self._bill_order_in_flight" in source
    assert "self._request(" not in source

    completion = _method_source("screens/pay_bills.py", "_finish_bill_order")
    assert "queued for manual completion" in completion
    assert "self._show_auth_required(message)" in completion


def test_dashboard_live_reads_run_concurrently_in_background_workers():
    home_service = Path("features/home/home_service.py").read_text(encoding="utf-8")
    home_method = _method_source("features/home/home_service.py", "get_dashboard")
    assert "ThreadPoolExecutor" in home_method
    for read in ("self.get_profile", "self.get_wallet", "self.get_transactions", "self.get_notifications"):
        assert f"executor.submit({read})" in home_method

    dashboard_method = _method_source("screens/dashboard.py", "_load_dashboard_worker")
    assert dashboard_method.count("submit_background(") >= 4
    for path in ("/auth/me", "/agents/me", "/wallet/me", "/wallet/transactions/me"):
        assert f'"{path}"' in dashboard_method
    first_result_wait = dashboard_method.index(".result()")
    assert all(
        dashboard_method.index("submit_background(", start) < first_result_wait
        for start in [dashboard_method.index("submit_background(")]
    )
    assert "Clock.schedule_once" in dashboard_method

