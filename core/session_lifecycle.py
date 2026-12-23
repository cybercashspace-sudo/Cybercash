"""Small, deterministic helpers for authenticated app lifecycle timeouts."""

from __future__ import annotations

import math
import time

SESSION_IDLE_TIMEOUT_SECONDS = 5 * 60


def background_idle_expired(paused_at, *, now=None, timeout=SESSION_IDLE_TIMEOUT_SECONDS) -> bool:
    """Return true only when a valid background interval reaches the timeout."""
    try:
        started = float(paused_at)
        current = time.time() if now is None else float(now)
        limit = float(timeout)
    except (TypeError, ValueError, OverflowError):
        return False
    if not all(math.isfinite(value) for value in (started, current, limit)):
        return False
    if started <= 0 or limit < 0 or current < started:
        return False
    return current - started >= limit


def previous_process_was_unclean(run_marker) -> bool:
    """A persisted running marker means the previous process did not stop cleanly."""
    return bool(run_marker)




def login_required_after_restart(run_marker, backgrounded_at, *, now=None, timeout=SESSION_IDLE_TIMEOUT_SECONDS) -> bool:
    """Require login after a process restart; handle five-minute idle in resume.

    Android does not reliably distinguish a user force-stop from the OS
    reclaiming a background process. The persisted run marker is therefore a
    secure restart boundary: any new process must authenticate again. A still-
    running process uses ``background_idle_expired`` on resume and remains
    signed in when the background interval is shorter than five minutes.
    ``backgrounded_at`` is kept in this signature for compatibility with the
    startup call and for callers that record lifecycle diagnostics.
    """
    del backgrounded_at, now, timeout
    return previous_process_was_unclean(run_marker)

