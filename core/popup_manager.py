from __future__ import annotations

import re
from typing import Callable, Optional

from kivy.metrics import dp
from kivy.uix.boxlayout import BoxLayout
from kivy.uix.floatlayout import FloatLayout
from kivy.uix.button import Button
from kivy.uix.label import Label
from kivy.uix.popup import Popup
from kivy.uix.scrollview import ScrollView
from kivy.graphics import Color, RoundedRectangle

from core.message_sanitizer import extract_backend_message

try:
    from kivymd.uix.label import MDIcon
except Exception:  # pragma: no cover - fallback for non-KivyMD tooling
    MDIcon = None


_DIALOG_BG_COLOR = (0.08, 0.10, 0.14, 0.98)
_ACCENT_GOLD = (0.94, 0.79, 0.46, 1)
_ACCENT_GOLD_SOFT = (0.93, 0.77, 0.39, 1)
_ACCENT_DARK_TEXT = (0.07, 0.08, 0.10, 1)
_TEXT_LIGHT = (0.92, 0.93, 0.95, 1)


def _normalize_whitespace(text: str) -> str:
    return re.sub(r"\s+", " ", str(text or "")).strip()


def _friendly_title(title: str) -> str:
    cleaned = _normalize_whitespace(title)
    return cleaned if cleaned else "Notice"


def _friendly_message(message: str) -> str:
    return extract_backend_message(message, fallback="Please review this message.")

def _static_document_message(message: str) -> str:
    """Return bundled, app-authored document text for a scrollable dialog.

    This path is reserved for fixed legal copy in the application. Backend and
    user-provided messages must continue through _friendly_message so the
    normal length and diagnostic redaction rules remain in force.
    """
    document = str(message or "").strip()
    if (
        not document
        or len(document) > 12000
        or any(ord(char) < 32 and char not in "\n\r\t" for char in document)
    ):
        return "The agreement could not be displayed. Please try again."
    return document



def _clear_active_dialog(owner, dialog_obj: Popup | None = None) -> None:
    current = getattr(owner, "_active_dialog", None)
    if dialog_obj is None or current is dialog_obj:
        owner._active_dialog = None


def _owner_is_active(owner) -> bool:
    """Prevent a delayed response from opening a dialog over another screen."""
    manager = getattr(owner, "manager", None)
    if manager is None:
        return True
    try:
        current_screen = getattr(manager, "current_screen", None)
        if current_screen is not None:
            return current_screen is owner
        current_name = str(getattr(manager, "current", "") or "").strip()
        owner_name = str(getattr(owner, "name", "") or "").strip()
        return not current_name or not owner_name or current_name == owner_name
    except Exception:
        # A transient manager lookup issue should not crash a response callback.
        return False


def _bind_popup_lifecycle(owner, popup: Popup) -> None:
    """Dismiss screen-owned dialogs on navigation and release their bindings."""
    def dismiss_when_owner_leaves(*_args):
        if getattr(owner, "_active_dialog", None) is popup:
            _dismiss_dialog(owner)

    bind = getattr(owner, "bind", None)
    unbind = getattr(owner, "unbind", None)
    if callable(bind):
        try:
            bind(on_leave=dismiss_when_owner_leaves)
        except Exception:
            pass

    def on_dismiss(*_args):
        if callable(unbind):
            try:
                unbind(on_leave=dismiss_when_owner_leaves)
            except Exception:
                pass
        _clear_active_dialog(owner, popup)

    popup.bind(on_dismiss=on_dismiss)


def _dismiss_dialog(owner) -> None:
    dialog = getattr(owner, "_active_dialog", None)
    if dialog is not None:
        try:
            dialog.dismiss()
        except Exception:
            pass
    _clear_active_dialog(owner)


def _make_text_label(text: str) -> Label:
    return Label(
        text=str(text or ""),
        color=_TEXT_LIGHT,
        halign="left",
        valign="top",
        font_size="15sp",
        text_size=(dp(300), None),
        size_hint_y=None,
    )


def _make_dialog_icon(icon: str = "information-outline"):
    if MDIcon is not None:
        icon_card = FloatLayout(size_hint=(None, None), size=(dp(54), dp(54)))
        icon_widget = MDIcon(
            icon=str(icon or "information-outline"),
            theme_text_color="Custom",
            text_color=_ACCENT_GOLD,
            font_size="30sp",
            size_hint=(None, None),
            size=(dp(28), dp(28)),
            text_size=(dp(28), dp(28)),
            halign="center",
            valign="center",
            pos_hint={"center_x": 0.5, "center_y": 0.5},
        )
        icon_card.add_widget(icon_widget)
        return icon_card

    icon_card = FloatLayout(size_hint=(None, None), size=(dp(54), dp(54)))
    icon_widget = Label(
        text="i",
        color=_ACCENT_GOLD,
        bold=True,
        font_size="26sp",
        size_hint=(None, None),
        size=(dp(28), dp(28)),
        text_size=(dp(28), dp(28)),
        halign="center",
        valign="center",
        pos_hint={"center_x": 0.5, "center_y": 0.5},
    )
    icon_card.add_widget(icon_widget)
    return icon_card


def _resize_label_text(label: Label):
    label.bind(
        width=lambda _i, w: setattr(label, "text_size", (max(1, w), None)),
        texture_size=lambda _i, ts: setattr(label, "height", max(dp(38), ts[1] + dp(4))),
    )


class SwipeDismissPopup(Popup):
    """Allow a left-edge right-swipe to close a modal on touch devices."""

    _swipe_key = "_cybercash_popup_swipe_start"

    def on_touch_down(self, touch):
        if self.collide_point(*touch.pos) and touch.x <= self.x + dp(36):
            touch.ud[self._swipe_key] = (self, touch.x, touch.y)
        return super().on_touch_down(touch)

    def on_touch_move(self, touch):
        origin = touch.ud.get(self._swipe_key)
        if origin and origin[0] is self:
            dx = touch.x - origin[1]
            dy = touch.y - origin[2]
            if dx >= dp(76) and dx > abs(dy) * 1.35:
                touch.ud.pop(self._swipe_key, None)
                self.dismiss()
                return True
        return super().on_touch_move(touch)

    def on_touch_up(self, touch):
        touch.ud.pop(self._swipe_key, None)
        return super().on_touch_up(touch)


def _make_popup(title: str, content, *, auto_dismiss: bool = False, height: float = 320) -> Popup:
    popup = SwipeDismissPopup(
        title=_friendly_title(title),
        content=content,
        auto_dismiss=bool(auto_dismiss),
        size_hint=(0.9, None),
        height=dp(height),
        separator_color=_ACCENT_GOLD,
        title_color=_ACCENT_GOLD,
        title_size="18sp",
        background_color=_DIALOG_BG_COLOR,
    )
    return popup


def _make_button(
    text: str,
    on_release: Callable,
    *,
    background_color=(0.20, 0.24, 0.31, 1),
    color=_TEXT_LIGHT,
) -> Button:
    btn = Button(
        text=str(text or "Close"),
        size_hint_y=None,
        height=dp(44),
        background_normal="",
        background_down="",
        background_color=background_color,
        color=color,
        font_size="15sp",
        bold=True,
    )
    btn.bind(on_release=on_release)
    return btn


def show_message_dialog(
    owner,
    *,
    title: str,
    message: str,
    close_label: str = "Close",
    on_close: Optional[Callable[[], None]] = None,
) -> None:
    if not _owner_is_active(owner):
        return
    _dismiss_dialog(owner)

    container = BoxLayout(
        orientation="vertical",
        spacing=dp(12),
        padding=[dp(14), dp(14), dp(14), dp(14)],
    )
    message_label = _make_text_label(_friendly_message(message))
    _resize_label_text(message_label)

    container.add_widget(_make_dialog_icon("information-outline"))

    scroll = ScrollView(do_scroll_x=False, bar_width=dp(3))
    message_box = BoxLayout(orientation="vertical", size_hint_y=None, padding=[0, 0, dp(4), 0])
    message_box.bind(minimum_height=message_box.setter("height"))
    message_box.add_widget(message_label)
    scroll.add_widget(message_box)

    close_state = {"called": False}

    def _resolve_close(*_args):
        if close_state["called"]:
            return
        close_state["called"] = True
        if on_close:
            on_close()

    def _on_close(*_args):
        _dismiss_dialog(owner)
        _resolve_close()

    actions = BoxLayout(orientation="horizontal", size_hint_y=None, height=dp(46), spacing=dp(10))
    actions.add_widget(
        _make_button(
            close_label,
            _on_close,
            background_color=_ACCENT_GOLD_SOFT,
            color=_ACCENT_DARK_TEXT,
        )
    )

    container.add_widget(scroll)
    container.add_widget(actions)

    popup = _make_popup(title, container, auto_dismiss=False, height=360)
    _bind_popup_lifecycle(owner, popup)
    popup.bind(on_dismiss=_resolve_close)
    owner._active_dialog = popup
    popup.open()


def show_backend_result_popup(owner, message: object, *, title: str = "Request update") -> None:
    """Show a sanitized backend outcome in a screen-owned dialog."""
    detail = extract_backend_message(message)
    if detail.lower().startswith(("loading ", "refreshing ", "checking ", "preparing ", "processing ", "submitting ")):
        from components.app_snackbar import show_app_snackbar

        show_app_snackbar(detail)
        return
    show_message_dialog(owner, title=title, message=detail, close_label="Close")


def show_dashboard_bell_dialog(owner, rows, *, unread_count: int, on_mark_read: Callable[[], None]) -> None:
    """Show a compact, screen-owned activity dialog with explicit read controls."""
    if not _owner_is_active(owner):
        return
    _dismiss_dialog(owner)

    container = BoxLayout(
        orientation="vertical",
        spacing=dp(8),
        padding=[dp(12), dp(10), dp(12), dp(10)],
    )
    heading = Label(
        text="Recent account activity",
        color=_ACCENT_GOLD,
        bold=True,
        halign="left",
        valign="middle",
        font_size="15sp",
        size_hint_y=None,
        height=dp(24),
    )
    container.add_widget(heading)

    scroll = ScrollView(do_scroll_x=False, bar_width=dp(2))
    list_box = BoxLayout(orientation="vertical", spacing=dp(7), size_hint_y=None)
    list_box.bind(minimum_height=list_box.setter("height"))
    safe_rows = [row for row in (rows or []) if isinstance(row, dict)][:3]
    if not safe_rows:
        empty = Label(
            text="You're all caught up. New account activity will appear here.",
            color=_TEXT_LIGHT,
            halign="left",
            valign="middle",
            font_size="14sp",
            size_hint_y=None,
            height=dp(62),
            text_size=(dp(280), None),
        )
        _resize_label_text(empty)
        list_box.add_widget(empty)
    else:
        for item in safe_rows:
            card = BoxLayout(
                orientation="vertical",
                spacing=dp(2),
                padding=[dp(10), dp(7), dp(10), dp(7)],
                size_hint_y=None,
                height=dp(72),
            )
            with card.canvas.before:
                Color(0.14, 0.16, 0.20, 1)
                background = RoundedRectangle(pos=card.pos, size=card.size, radius=[dp(10)])
            card.bind(
                pos=lambda widget, value, shape=background: setattr(shape, "pos", value),
                size=lambda widget, value, shape=background: setattr(shape, "size", value),
            )
            title = Label(
                text=_normalize_whitespace(item.get("title") or "Transaction")[:54],
                color=_ACCENT_GOLD,
                bold=True,
                halign="left",
                valign="middle",
                shorten=True,
                font_size="13sp",
                size_hint_y=None,
                height=dp(20),
            )
            title.bind(width=lambda label, width: setattr(label, "text_size", (width, None)))
            detail = Label(
                text=_normalize_whitespace(item.get("detail") or "Transaction details unavailable")[:94],
                color=_TEXT_LIGHT,
                halign="left",
                valign="middle",
                shorten=True,
                font_size="11sp",
                size_hint_y=None,
                height=dp(18),
            )
            detail.bind(width=lambda label, width: setattr(label, "text_size", (width, None)))
            date_ref = Label(
                text=_normalize_whitespace(item.get("date_ref") or "Date unavailable")[:76],
                color=(0.72, 0.75, 0.80, 1),
                halign="left",
                valign="middle",
                shorten=True,
                font_size="10sp",
                size_hint_y=None,
                height=dp(16),
            )
            date_ref.bind(width=lambda label, width: setattr(label, "text_size", (width, None)))
            card.add_widget(title)
            card.add_widget(detail)
            card.add_widget(date_ref)
            list_box.add_widget(card)
    scroll.add_widget(list_box)
    container.add_widget(scroll)

    actions = BoxLayout(orientation="horizontal", size_hint_y=None, height=dp(44), spacing=dp(8))
    popup = _make_popup("CYBER CASH", container, auto_dismiss=False, height=330)

    def close_dialog(*_args):
        _dismiss_dialog(owner)

    def mark_and_close(*_args):
        _dismiss_dialog(owner)
        if callable(on_mark_read):
            on_mark_read()

    actions.add_widget(_make_button("Close", close_dialog))
    mark_button = _make_button(
        "Mark as read",
        mark_and_close,
        background_color=_ACCENT_GOLD_SOFT if unread_count > 0 else (0.24, 0.26, 0.29, 1),
        color=_ACCENT_DARK_TEXT if unread_count > 0 else (0.65, 0.66, 0.68, 1),
    )
    mark_button.disabled = unread_count <= 0
    actions.height = dp(44)
    container.add_widget(actions)

    _bind_popup_lifecycle(owner, popup)
    owner._active_dialog = popup
    popup.open()


def show_confirm_dialog(
    owner,
    *,
    title: str,
    message: str,
    on_confirm: Callable[[], None],
    confirm_label: str = "Confirm",
    cancel_label: str = "Cancel",
    on_cancel: Optional[Callable[[], None]] = None,
    message_is_static_document: bool = False,
) -> None:
    if not _owner_is_active(owner):
        return
    _dismiss_dialog(owner)

    container = BoxLayout(
        orientation="vertical",
        spacing=dp(12),
        padding=[dp(14), dp(14), dp(14), dp(14)],
    )
    display_message = (
        _static_document_message(message)
        if message_is_static_document
        else _friendly_message(message)
    )
    message_label = _make_text_label(display_message)
    _resize_label_text(message_label)

    container.add_widget(_make_dialog_icon("help-circle-outline"))

    scroll = ScrollView(do_scroll_x=False, bar_width=dp(3))
    message_box = BoxLayout(orientation="vertical", size_hint_y=None, padding=[0, 0, dp(4), 0])
    message_box.bind(minimum_height=message_box.setter("height"))
    message_box.add_widget(message_label)
    scroll.add_widget(message_box)

    cancel_state = {"resolved": False}

    def _resolve_cancel(*_args):
        if cancel_state["resolved"]:
            return
        cancel_state["resolved"] = True
        if on_cancel:
            on_cancel()

    def _on_cancel(*_args):
        _dismiss_dialog(owner)
        _resolve_cancel()

    def _on_confirm(*_args):
        cancel_state["resolved"] = True
        _dismiss_dialog(owner)
        on_confirm()

    actions = BoxLayout(orientation="horizontal", size_hint_y=None, height=dp(46), spacing=dp(10))
    actions.add_widget(_make_button(cancel_label or "Cancel", _on_cancel))
    actions.add_widget(
        _make_button(
            confirm_label or "Confirm",
            _on_confirm,
            background_color=_ACCENT_GOLD_SOFT,
            color=_ACCENT_DARK_TEXT,
        )
    )

    container.add_widget(scroll)
    container.add_widget(actions)

    popup = _make_popup(title or "Confirm Action", container, auto_dismiss=False, height=360)
    _bind_popup_lifecycle(owner, popup)
    popup.bind(on_dismiss=_resolve_cancel)
    owner._active_dialog = popup
    popup.open()


def show_custom_dialog(
    owner,
    *,
    title: str,
    content_cls,
    close_label: str = "Close",
    on_close: Optional[Callable[[], None]] = None,
    auto_dismiss: bool = True,
):
    if not _owner_is_active(owner):
        return None
    _dismiss_dialog(owner)

    container = BoxLayout(
        orientation="vertical",
        spacing=dp(12),
        padding=[dp(12), dp(12), dp(12), dp(12)],
    )

    content_holder = ScrollView(do_scroll_x=False, bar_width=dp(3))
    content_wrapper = BoxLayout(orientation="vertical", size_hint_y=None)
    content_wrapper.bind(minimum_height=content_wrapper.setter("height"))
    if hasattr(content_cls, "size_hint_y"):
        try:
            content_cls.size_hint_y = None if content_cls.size_hint_y is None else content_cls.size_hint_y
        except Exception:
            pass
    content_wrapper.add_widget(content_cls)
    content_holder.add_widget(content_wrapper)

    close_state = {"called": False}

    def _resolve_close(*_args):
        if close_state["called"]:
            return
        close_state["called"] = True
        if on_close:
            on_close()

    def _on_close(*_args):
        _dismiss_dialog(owner)
        _resolve_close()

    actions = BoxLayout(orientation="horizontal", size_hint_y=None, height=dp(46), spacing=dp(10))
    actions.add_widget(
        _make_button(
            close_label,
            _on_close,
            background_color=_ACCENT_GOLD_SOFT,
            color=_ACCENT_DARK_TEXT,
        )
    )

    container.add_widget(content_holder)
    container.add_widget(actions)

    popup = _make_popup(title, container, auto_dismiss=bool(auto_dismiss), height=430)
    _bind_popup_lifecycle(owner, popup)
    popup.bind(on_dismiss=_resolve_close)
    owner._active_dialog = popup
    popup.open()
    return popup
