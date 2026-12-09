"""Keep the real reason when a track fails inside the core downloader.

With concurrent downloads > 1 the core runs ``download_track(verbose=False)``.
Its message ``Download failed: <reason>`` then goes into a no-op printer, and
``return_with_blank_line(None)`` writes only ``Download failed`` into error.txt
(core orpheus/music_downloader.py, ORPHEUS_REF d8f339e). The core is pinned
upstream code, so the fix sits here: :func:`install` wraps the core's
``_log_track_download_error``. When the core only knows ``Download failed`` and
the call comes from inside the ``except`` block of ``download_track``, the text
of that exception becomes the reason. The wrapper remembers the reason per
thread, so gui.py's concurrent worker can show it in the failed-tracks list
(:func:`failed_track_error`).
"""

from __future__ import annotations

import sys
import threading

GENERIC_REASON = "Download failed"

_state = threading.local()


def reset() -> None:
    """Forget the reason of the previous track in this thread."""
    _state.reason = None


def failed_track_error() -> Exception:
    """Exception for a track whose download_track returned None."""
    return Exception(getattr(_state, "reason", None) or GENERIC_REASON)


def _exception_handled_in_download_track():
    """The exception download_track is handling right now, else None.

    An exception handled further up (e.g. a retry handler around the call) has
    its first traceback frame elsewhere and is ignored.
    """
    exc = sys.exc_info()[1]
    tb = getattr(exc, "__traceback__", None)
    if tb is None or tb.tb_frame.f_code.co_name != "download_track":
        return None
    return exc


def _one_line(text: str) -> str:
    return " ".join(str(text).split())


def resolve_reason(reason, simplify=None):
    """Reason for error.txt and the failed list; replaces only the generic text."""
    if not reason or str(reason).strip() == GENERIC_REASON:
        exc = _exception_handled_in_download_track()
        if exc is not None and str(exc).strip():
            text = simplify(str(exc)) if simplify else str(exc)
            if text and _one_line(text):
                reason = _one_line(text)
    # The failed list reads one "NN/NN ❌ name: reason (failed)" line per track.
    listed = _one_line(reason) if reason else ""
    _state.reason = None if not listed or listed == GENERIC_REASON else listed
    return reason


def install(downloader_cls, simplify=None) -> None:
    """Wrap downloader_cls._log_track_download_error once."""
    original = downloader_cls._log_track_download_error
    if getattr(original, "_keeps_failure_reason", False):
        return

    def _log_track_download_error(self, reason, *args, **kwargs):
        try:
            reason = resolve_reason(reason, simplify)
        except Exception:
            _state.reason = None  # a better reason must never stop the error log
        return original(self, reason, *args, **kwargs)

    _log_track_download_error._keeps_failure_reason = True
    downloader_cls._log_track_download_error = _log_track_download_error
