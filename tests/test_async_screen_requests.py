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
    assert "threading.Thread" in source
    assert "self._request(method, path, **request_kwargs)" in source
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
