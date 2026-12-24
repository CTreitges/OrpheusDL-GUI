"""One file over HTTP for gui.py's ``cancellable_download_file``: complete, or an error.

Before, an error answer was saved as if it were the file, so TIDAL put a track
together with a part missing and reported success. A connection that broke off
left half a file behind, and a silent server held the download forever.

:func:`fetch` hands out the data of a good answer only and raises for everything
else. The network part runs in a thread of its own, because a blocked connection
cannot be interrupted: the caller only waits on a queue and can stop any time.
Files are written by the caller alone.

Errors keep the type ``requests`` gives them, but not its text: that holds the
address, which can carry a token, and ends up in the failed list and error.txt.
"""

from __future__ import annotations

import functools
import os
import queue
import re
import threading
import time
import uuid

import requests
from urllib3.exceptions import ConnectTimeoutError, NewConnectionError, ReadTimeoutError

CONNECT_TIMEOUT = 10  # seconds, per attempt
STALL_TIMEOUT = 60  # seconds without any data, not for the whole download
CONNECT_ATTEMPTS = 3
CHUNK_SIZE = 16 * 1024
_WAITING_CHUNKS = 64
_POLL = 0.2

_END = object()
_thread = threading.local()


def part_path(path) -> str:
    """Name for the file while it loads: in the same folder, so it can be renamed at the end."""
    return os.path.join(os.path.dirname(path), f".~{uuid.uuid4().hex[:8]}.part")


def put_in_place(part, target) -> None:
    """Rename the complete file. On Windows a virus scanner or a player can hold it for a moment."""
    for _attempt in range(5):
        try:
            os.replace(part, target)
            return
        except PermissionError:
            time.sleep(_POLL)
    raise PermissionError("The file is open in another program and could not be replaced")


def fetch(session, url, headers, check_cancelled):
    """Yield the length of the file first (None if unknown), then its data.

    ``check_cancelled`` is called several times a second and raises to stop.
    """
    items: queue.Queue = queue.Queue(maxsize=_WAITING_CHUNKS)
    stop = threading.Event()

    def put(item) -> bool:
        while not stop.is_set():
            try:
                items.put(item, timeout=_POLL)
                return True
            except queue.Full:
                pass
        return False

    def load():
        _thread.stop = stop
        response = None
        try:
            response = session.get(url, stream=True, headers=headers, timeout=(CONNECT_TIMEOUT, STALL_TIMEOUT))
            if response.status_code != 200:  # also "no content" or a part nobody asked for
                put(requests.exceptions.HTTPError(f"The server answered with status {response.status_code}"))
                return
            length = str(response.headers.get("content-length") or "")
            length = int(length) if length.isdecimal() else None
            if not put(length):
                return
            received = 0
            for chunk in response.iter_content(chunk_size=CHUNK_SIZE):
                received += len(chunk)
                if chunk and not put(chunk):
                    return
            # A compressed transfer announces its compressed length, the data here is unpacked.
            if length is not None and received != length and not response.headers.get("content-encoding"):
                put(requests.exceptions.ChunkedEncodingError(
                    f"The file is incomplete ({received:,} of {length:,} bytes)"))
                return
            if not received:
                put(requests.exceptions.ChunkedEncodingError("The server sent an empty file"))
                return
            put(_END)
        except BaseException as exc:  # else the caller would wait forever
            put(without_address(exc))
        finally:
            if response is not None:
                response.close()

    threading.Thread(target=load, name="file-download", daemon=True).start()
    try:
        while True:
            check_cancelled()
            try:
                item = items.get(timeout=_POLL)
            except queue.Empty:
                continue
            if item is _END:
                return
            if isinstance(item, BaseException):
                raise item
            yield item
    finally:
        stop.set()


def is_cancelled() -> bool:
    """In a thread of :func:`fetch`: whether nobody waits for this file any more."""
    stop = getattr(_thread, "stop", None)
    return stop is not None and stop.is_set()


def limit_pause(seconds):
    """A server may ask for a pause before the next attempt, but not for hours."""
    return min(seconds, STALL_TIMEOUT) if seconds else seconds


def stop_retrying(error, history) -> bool:
    """For the retry policy of the session: whether another attempt makes no sense."""
    if is_cancelled():
        return True
    if _is_connect_timeout(error):
        return 1 + sum(_is_connect_timeout(attempt.error) for attempt in history) >= CONNECT_ATTEMPTS
    return isinstance(error, ReadTimeoutError)  # each attempt would wait STALL_TIMEOUT again


def _is_connect_timeout(error) -> bool:
    # A server that is silent during the TLS handshake counts as a read timeout for urllib3.
    if isinstance(error, ReadTimeoutError):
        return str(error).endswith(f"(read timeout={CONNECT_TIMEOUT})")
    # urllib3 1.x derives a refused connection from the timeout.
    return isinstance(error, ConnectTimeoutError) and not isinstance(error, NewConnectionError)


def without_address(exc) -> Exception:
    """The same kind of error with a text for people, without address, token or host."""
    kinds = requests.exceptions
    cause = exc.args[0] if exc.args else None
    cause = getattr(cause, "reason", None) or cause
    if isinstance(exc, kinds.SSLError):
        text = "No secure connection to the server, its certificate may be invalid"
    elif _is_connect_timeout(cause):
        text = "No connection to the server"
    elif isinstance(exc, kinds.ReadTimeout) or isinstance(cause, ReadTimeoutError):
        text = f"The server sent no data for {STALL_TIMEOUT} seconds"
    elif isinstance(exc, kinds.RetryError):
        status = re.search(r"\b[45]\d\d\b", str(cause))
        text = f"The server answered with status {status.group()}" if status else "The server only sent errors"
    elif isinstance(exc, (kinds.ChunkedEncodingError, kinds.ContentDecodingError)):
        text = "The transfer stopped before the file was complete"
    elif isinstance(exc, kinds.ConnectionError):
        text = "No connection to the server"
    else:
        text = f"The file could not be loaded ({type(exc).__name__})"
    return (type(exc) if isinstance(exc, kinds.RequestException) else kinds.RequestException)(text)


def keep_going_without_extras(core, cancelled) -> None:
    """A missing cover or booklet must not end a track, an album or a playlist.

    The module ``orpheus.music_downloader`` loads most of them without catching
    errors. Tracks still raise, the core handles them itself. ``cancelled`` is the
    error of a cancelled download, which always passes.
    """
    download_file, download_to_temp, tag_file = core.download_file, core.download_to_temp, core.tag_file

    def attempt(what, load, *args, **kwargs):
        try:
            return load(*args, **kwargs)
        except cancelled:
            raise
        except Exception as exc:
            print(f"{what} not saved: {exc}")
            return None

    @functools.wraps(download_file)
    def extras_may_fail(url, file_location, *args, **kwargs):
        if "skip_if_exists" in kwargs:  # only tracks come with it
            return download_file(url, file_location, *args, **kwargs)
        name = os.path.basename(file_location)
        return attempt(name if "." in name else "Cover", download_file, url, file_location, *args, **kwargs)

    core.download_file = extras_may_fail
    if getattr(tag_file, "_may_miss_cover", False):
        return

    @functools.wraps(download_to_temp)
    def album_cover_may_fail(*args, **kwargs):  # the core's only use of it
        return attempt("Album cover", download_to_temp, *args, **kwargs) or ""

    @functools.wraps(tag_file)
    def tag_without_missing_cover(file_path, image_path, *args, **kwargs):
        return tag_file(file_path, image_path if image_path and os.path.isfile(image_path) else None, *args, **kwargs)

    tag_without_missing_cover._may_miss_cover = True
    core.download_to_temp = album_cover_may_fail
    core.tag_file = tag_without_missing_cover
