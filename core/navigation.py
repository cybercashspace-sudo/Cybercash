from __future__ import annotations

from kivy.clock import Clock

from components.transitions import smooth_switch_screen


def resolve_transition_style(target: str, previous: str = "") -> str:
    target = str(target or "").strip()
    if target in {"deposit", "withdraw", "p2p_transfer"}:
        return "slide_right"
    if target in {"login", "register", "otp", "reset_pin", "splash"}:
        return "fade"
    return "fade"


def navigate(
    manager,
    target: str,
    previous: str = "",
    *,
    fallback: str = "login",
    transition_style: str | None = None,
) -> bool:
    if manager is None:
        return False

    target = str(target or "").strip()
    if not target:
        return False

    style = str(transition_style or "").strip() or resolve_transition_style(target, previous)
    if smooth_switch_screen(manager, target, style=style):
        return True
    if fallback:
        return smooth_switch_screen(manager, fallback, style="fade")
    return False


def _dismiss_active_popup(owner) -> bool:
    # Central dialogs use _active_dialog; a few full-screen workflows retain
    # their own popup handle. Check those handles too for Android system Back.
    for attribute in (
        "_active_dialog",
        "_action_popup",
        "_more_actions_popup",
        "_app_update_popup",
        "_file_popup",
    ):
        popup = getattr(owner, attribute, None)
        if popup is None:
            continue
        is_open = getattr(popup, "is_open", None)
        if is_open is False:
            continue
        dismiss = getattr(popup, "dismiss", None)
        if not callable(dismiss):
            continue
        try:
            dismiss()
        except Exception:
            continue
        if attribute != "_active_dialog" and getattr(owner, attribute, None) is popup:
            try:
                setattr(owner, attribute, None)
            except Exception:
                pass
        return True
    return False


def _queue_back_after_transition(owner, manager) -> bool:
    if getattr(manager, "_cybercash_back_queued", False):
        return True
    try:
        duration = float(getattr(getattr(manager, "transition", None), "duration", 0.12) or 0.12)
    except (TypeError, ValueError):
        duration = 0.12
    manager._cybercash_back_queued = True
    # A Back press supersedes a queued destination from rapid navigation taps.
    manager._cybercash_pending_target = ""
    manager._cybercash_pending_style = ""

    def resume_back(_dt):
        manager._cybercash_back_retry_event = None
        manager._cybercash_back_queued = False
        if getattr(manager, "_cybercash_nav_busy", False):
            return _queue_back_after_transition(owner, manager)
        active_owner = getattr(manager, "current_screen", None) or owner
        if getattr(active_owner, "manager", None) is manager:
            return navigate_back(active_owner)
        return False

    try:
        manager._cybercash_back_retry_event = Clock.schedule_once(
            resume_back, max(0.16, duration + 0.04)
        )
        return True
    except Exception:
        manager._cybercash_back_queued = False
        manager._cybercash_back_retry_event = None
        return False


def navigate_back(owner) -> bool:
    """Dismiss an open popup first, otherwise return to the actual prior screen."""
    if _dismiss_active_popup(owner):
        return True

    manager = getattr(owner, "manager", None)
    if manager is None:
        return False
    if getattr(manager, "_cybercash_nav_busy", False):
        return _queue_back_after_transition(owner, manager)

    current = str(getattr(manager, "current", "") or "").strip()
    history = list(getattr(manager, "_cybercash_screen_history", []) or [])
    target = ""
    fallback_target = str(getattr(manager, "_cybercash_back_fallback_target", "") or "").strip()
    if not history and fallback_target and current == fallback_target:
        return False
    while history:
        candidate = str(history[-1] or "").strip()
        if candidate and candidate != current and candidate != "splash" and manager.has_screen(candidate):
            target = candidate
            break
        history.pop()
    target_from_history = bool(target)
    if target:
        manager._cybercash_screen_history = history
    else:
        candidate = str(getattr(manager, "previous_screen", "") or "").strip()
        if candidate and candidate != current and candidate != "splash" and manager.has_screen(candidate):
            target = candidate

    if not target:
        return False

    manager._cybercash_back_navigation = True
    try:
        navigated = navigate(
            manager,
            target,
            fallback="",
            transition_style="slide_right",
        )
        if navigated and not target_from_history:
            manager._cybercash_back_fallback_target = target
        return navigated
    finally:
        manager._cybercash_back_navigation = False
