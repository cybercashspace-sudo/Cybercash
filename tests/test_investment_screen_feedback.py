from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


def _read(path):
    return (ROOT / path).read_text(encoding="utf-8")


def test_investment_actions_have_visible_wait_states_and_duplicate_guards():
    source = _read("screens/investments.py")
    assert 'investment_button_text = StringProperty("Invest Now")' in source
    assert 'self.investment_button_text = "Please wait..."' in source
    assert 'self.payout_button_text = "Please wait..."' in source
    assert 'text: root.active_load_button_text' in source
    assert 'disabled: root.investment_busy' in source
    assert 'disabled: root.payout_busy' in source
    assert 'disabled: root.active_load_busy' in source
    assert 'except Exception:\n            self._investment_busy = False' in source


def test_uncertain_investment_failure_keeps_idempotency_key():
    source = _read("screens/investments.py")
    assert 'if 400 <= status_code < 500 and status_code not in {408, 409, 425, 429}:' in source
    assert "timeouts and server" in source


def test_insufficient_balance_response_is_actionable_and_sanitized():
    from core.message_sanitizer import extract_backend_message

    message = extract_backend_message({"detail": "Insufficient available balance. Required: 20, Available: 5"})
    assert message == "Your available balance is too low for this amount. Add funds or enter a smaller amount and try again."
