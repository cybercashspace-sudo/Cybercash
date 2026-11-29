from __future__ import annotations

from kivy.clock import Clock
from kivy.uix.screenmanager import FadeTransition, NoTransition, SlideTransition

DEFAULT_TRANSITION_DURATION = 0.12


def _default_transition(duration: float = DEFAULT_TRANSITION_DURATION):
    return FadeTransition(duration=max(0.10, float(duration or DEFAULT_TRANSITION_DURATION)))


def _build_transition(style: str, duration: float):
    style = str(style or "").strip().lower()
    duration = max(0.10, float(duration or DEFAULT_TRANSITION_DURATION))

    if style == "none":
        return NoTransition()
    if style == "slide_right":
        return SlideTransition(direction="right", duration=min(duration, 0.14))
    if style == "slide_left":
        return SlideTransition(direction="left", duration=min(duration, 0.14))
    if style in {"fade", "fade_up"}:
        return FadeTransition(duration=duration)
    return FadeTransition(duration=duration)


def _cancel_restore_event(manager) -> None:
    event = getattr(manager, "_cybercash_restore_event", None)
    if event is None:
        return
    try:
        event.cancel()
    except Exception:
        pass
    finally:
        manager._cybercash_restore_event = None


def smooth_switch_screen(
    manager,
    target: str,
    *,
    duration: float = DEFAULT_TRANSITION_DURATION,
    style: str = "fade_up",
) -> bool:
    """Switch screens with built-in Kivy transitions and a short lock.

    The helper intentionally avoids manual widget animations. That keeps the
    implementation light on low-end phones and prevents callback buildup when
    users tap navigation controls repeatedly.
    """

    if manager is None:
        return False

    target = str(target or "").strip()
    if not target:
        return False

    current = getattr(manager, "current_screen", None)
    if current is None:
        try:
            manager.current = target
        except Exception:
            return False
        return True

    if str(getattr(current, "name", "") or "") == target:
        # A tap on the screen already being shown is the newest navigation
        # choice, so discard any different destination queued mid-transition.
        manager._cybercash_pending_target = ""
        manager._cybercash_pending_style = ""
        return True

    try:
        manager.get_screen(target)
    except Exception:
        try:
            manager.current = target
        except Exception:
            return False
        return True

    if getattr(manager, "_cybercash_nav_busy", False):
        # Keep the most recent tap and apply it as soon as the current short
        # animation ends. Bottom navigation taps are never discarded.
        manager._cybercash_pending_target = target
        manager._cybercash_pending_style = str(style or "fade")
        return True

    _cancel_restore_event(manager)
    manager._cybercash_nav_busy = True
    manager._cybercash_pending_target = target
    transition = _build_transition(style, duration)
    manager.transition = transition
    transition_duration = max(0.0, float(getattr(transition, "duration", 0.0) or 0.0))

    history = list(getattr(manager, "_cybercash_screen_history", []) or [])
    if bool(getattr(manager, "_cybercash_back_navigation", False)):
        while history and history[-1] != target:
            history.pop()
        if history and history[-1] == target:
            history.pop()
    else:
        current_name = str(getattr(current, "name", "") or "").strip()
        if current_name and (not history or history[-1] != current_name):
            history.append(current_name)
            history = history[-32:]
        manager._cybercash_back_fallback_target = ""

    try:
        manager.current = target
        manager._cybercash_screen_history = history
    except Exception:
        manager._cybercash_nav_busy = False
        manager._cybercash_pending_target = ""
        manager._cybercash_pending_style = ""
        manager.transition = _default_transition()
        return False

    def _restore_default(_dt):
        pending = str(getattr(manager, "_cybercash_pending_target", "") or "").strip()
        pending_style = str(getattr(manager, "_cybercash_pending_style", "") or "fade")
        manager._cybercash_nav_busy = False
        manager._cybercash_pending_target = ""
        manager._cybercash_pending_style = ""
        manager.transition = _default_transition()
        manager._cybercash_restore_event = None
        if pending and pending != str(getattr(manager, "current", "") or "").strip():
            smooth_switch_screen(manager, pending, style=pending_style)

    manager._cybercash_restore_event = Clock.schedule_once(_restore_default, transition_duration + 0.02)
    return True
