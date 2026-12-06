import inspect

from screens.cards import KV, VirtualCardScreen


def test_virtual_card_request_uses_backend_route_and_confirms_wallet_fee():
    source = inspect.getsource(VirtualCardScreen)

    assert 'text: "Request Card"' in KV
    assert "configured card issuance fee" in source
    assert '"/virtualcards/request"' in source


def test_card_backend_errors_are_safe_for_user_popups():
    safe = VirtualCardScreen._friendly_card_error(
        {"detail": "Traceback: SELECT card_number, cvv FROM virtualcards"},
        "Card update failed. Please try again.",
    )

    assert safe == "Something went wrong on the server. Please try again."
    assert "cvv" not in safe.lower()


def test_card_details_are_hidden_after_screen_exit():
    source = VirtualCardScreen.on_leave.__code__.co_names

    assert "_raw_number" in source
    assert "_raw_cvv" in source
    assert "details_visible" in source


def test_card_backend_result_text_is_not_rendered_below_the_screen():
    assert "root.feedback_text" not in KV


def test_card_screen_keeps_issuance_cvv_once_and_clears_it_when_leaving():
    source = inspect.getsource(VirtualCardScreen)
    assert "_pending_one_time_cvv" in source
    assert "shown once" in source
    assert "self._pending_one_time_cvv = \"\"" in source


def test_virtual_card_response_does_not_expose_stored_cvv_hash():
    from backend.schemas.virtual_card import VirtualCardInDB

    assert "cvv_hashed" not in VirtualCardInDB.model_fields
    assert "cvv" in VirtualCardInDB.model_fields

def test_card_hero_matches_demo_branding_while_rendering_live_card_values():
    assert "CARD_GREEN" in KV
    assert 'style: "outlined"' in KV
    assert "line_color: GOLD_SOFT" in KV
    assert "credit-card-chip-outline" in KV
    assert "contactless-payment" in KV
    assert 'text: root.card_number_display' in KV
    assert 'text: root.cardholder' in KV
    assert 'text: root.expiry' in KV
    assert 'text: root.card_status' in KV
    assert 'text: root.card_currency' in KV
    assert "4000 1234 5678 9010" not in KV
    assert "VISA" not in KV

def test_card_load_field_uses_supported_shared_text_field_mode():
    # AppTextField in this app does not accept KivyMD's newer "outlined" mode.
    assert 'mode: "rectangle"' in KV
    assert 'mode: "outlined"' not in KV

def test_card_screen_copy_is_concise_and_live_values_remain_bound():
    assert 'text: "External use depends on issuer support."' in KV
    assert 'text: "Transactions"' in KV
    assert "licensed card issuer" not in KV
    assert "SECURE  •  DIGITAL  •  CONNECTED" not in KV
    assert "This amount is loaded from your wallet into the card." not in KV
    assert "The CVV stays hidden unless the card provider exposes it securely." not in KV
    assert "text: root.card_number_display" in KV
    assert "text: root.cardholder" in KV
    assert "text: root.card_balance_display" in KV
    assert '"/virtualcards/me"' in inspect.getsource(VirtualCardScreen)
    source = inspect.getsource(VirtualCardScreen)
    assert "configured card issuance fee" in source
    assert "shown once" in source

def test_card_cvv_and_recent_transactions_are_clear_and_compact():
    source = inspect.getsource(VirtualCardScreen)
    assert 'self.cvv = self._raw_cvv if self._raw_cvv else "Not available"' in source
    assert VirtualCardScreen._format_transaction_timestamp("2026-12-06T14:07:59Z") == "06 Dec · 14:07"
    assert VirtualCardScreen._friendly_transaction_title({}, "VIRTUAL_CARD_ISSUANCE_FEE") == "Card fee"
    assert VirtualCardScreen._friendly_transaction_title({"merchant_name": "  Demo   Store "}, "CARD_SPEND") == "Demo Store"

def test_card_cvv_and_transaction_rows_have_bounded_layout_and_details_popup():
    assert 'height: dp(46 * root.layout_scale)' in KV
    assert 'height: dp(48 * root.layout_scale)' in KV
    source = inspect.getsource(VirtualCardScreen)
    assert 'height=dp(68 * self.layout_scale)' in source
    assert 'width=dp(118 * self.layout_scale)' in source
    assert 'max_lines=1' in source
    assert 'message=' in source and 'Reference: {reference}' in source
    assert 'card.bind(on_release=' in source
    assert '"/virtualcards/{card_id}/transactions"' in source
