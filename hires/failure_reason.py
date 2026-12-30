"""Keep the real reason when a track fails inside the core downloader.

With concurrent downloads > 1 the core runs ``download_track(verbose=False)``.
Its message ``Download failed: <reason>`` then goes into a no-op printer, and
``return_with_blank_line(None)`` writes only ``Download failed`` into error.txt
(core orpheus/music_downloader.py, ORPHEUS_REF d8f339e). The core is pinned
upstream code, so the fix sits here: :func:`install` wraps the core's
``_log_track_download_error``. When the core only knows ``Download failed`` and
the call comes from inside the ``except`` block of ``download_track``, the text
of that exception becomes the reason. The wrapper remembers the reason per
thread, so gui.py can show it in the failed-tracks list: its concurrent worker
through :func:`failed_track_error`, a single track through :func:`track_failure`.
"""

from __future__ import annotations

import re
import sys
import threading
from typing import NamedTuple

GENERIC_REASON = "Download failed"
# download_track returns this text, not None, for a track the service does not have.
UNAVAILABLE_RESULT = "This song is unavailable."
RATE_LIMITED_RESULT = "RATE_LIMITED"
MAX_LISTED = 200  # characters of a reason in the failed list
MAX_TEXT = 5000  # 320 KB of brackets would keep the core's simplifier busy for some 40 seconds
#: Behind an address or a path: "?api_token=...". That part can hold a sign-in code. It may
#: contain an apostrophe; a backslash belongs to it unless it escapes the closing quote in JSON.
_QUERY = re.compile(r"""[?#][^\s"'<>?#=]*=(?:[^\s"<>\\]|\\(?!"))*""")

_state = threading.local()


class TrackStart(NamedTuple):
    """A single track begins; ``name`` stands for it until the core prints its title."""

    name: str


class TrackFailure(NamedTuple):
    """Name (None if the core did not get that far) and reason of one failed track."""

    name: str | None
    reason: str


def reset() -> None:
    """Forget the reason of the previous track in this thread."""
    _state.reason = None
    _state.name = None


def failed_track_error() -> Exception:
    """Exception for a track whose download_track returned None."""
    return Exception(getattr(_state, "reason", None) or GENERIC_REASON)


def track_start(track_id) -> TrackStart:
    if isinstance(track_id, dict):
        track_id = track_id.get("id")
    text = _one_line(getattr(track_id, "id", track_id) or "")
    # Some services pass a whole dictionary as text, that is no name for the list.
    return TrackStart(f"Track {text}" if text and len(text) <= 80 and "{" not in text and "%7B" not in text
                      else "Unknown track")


def track_failure(result) -> TrackFailure | None:
    """What the failed list needs for the result of download_track, None if it did not fail."""
    if result == RATE_LIMITED_RESULT:
        return TrackFailure(None, "Rate limited")
    if result is None or result == UNAVAILABLE_RESULT:
        return TrackFailure(getattr(_state, "name", None), str(failed_track_error()))
    return None


def split_failed_entry(entry: str, names) -> tuple[str, str]:
    """Split "name: reason" of a failed line; ``names`` holds the names that contain ": " themselves."""
    entry += " "  # an exception without a text leaves "name:"
    cut = entry.rfind(": ")
    while cut > 0:
        if entry[:cut] in names:
            return entry[:cut], entry[cut + 2:].strip()
        cut = entry.rfind(": ", 0, cut)
    name, _, reason = entry.partition(": ")
    return name.strip(), reason.strip()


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


def hide_codes(text) -> str:
    """The text without what follows the "?" of an address."""
    return _QUERY.sub("?…", str(text))


def listed(text) -> str:
    """What list and log show of an error: one short line without sign-in codes."""
    line = hide_codes(_one_line(text))
    return line if len(line) <= MAX_LISTED else line[:MAX_LISTED - 3] + "..."


def shortened(text) -> str:
    """The text without sign-in codes, short enough for the log and for the core's simplifier."""
    return hide_codes(text)[:MAX_TEXT]


def _simplified(text, simplify) -> str:
    # Codes first: the simplifier may keep only what follows the last colon, without the "?".
    text = shortened(text)
    return simplify(text) if simplify else text


def clean_simplifier(core) -> None:
    """Hide codes from the core's simplify_error_message too, once.

    The core calls it itself before it prints "Download failed: ..." and before it writes error.txt.
    """
    original = getattr(core, "simplify_error_message", None)
    if original is None or getattr(original, "_sees_no_codes", False):
        return

    def simplify_error_message(error_str):
        return _simplified(error_str, original)

    simplify_error_message._sees_no_codes = True
    core.simplify_error_message = simplify_error_message


def resolve_reason(reason, simplify=None):
    """Reason for error.txt and the failed list; replaces only the generic text."""
    if not reason or str(reason).strip() == GENERIC_REASON:
        exc = _exception_handled_in_download_track()
        if exc is not None and str(exc).strip():
            text = _simplified(exc, simplify)
            if text and _one_line(text):
                reason = _one_line(text)
    # The failed list reads one "NN/NN ❌ name: reason (failed)" line per track. It says what
    # error.txt says: the raw text of an exception can hold an address with a token.
    line = listed(_simplified(reason, simplify)) if reason else ""
    _state.reason = None if not line or line == GENERIC_REASON else line
    return hide_codes(reason) if reason else reason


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
        name = getattr(kwargs.get("track_info"), "name", None)
        _state.name = _one_line(name) if name else None
        return original(self, reason, *args, **kwargs)

    _log_track_download_error._keeps_failure_reason = True
    downloader_cls._log_track_download_error = _log_track_download_error
