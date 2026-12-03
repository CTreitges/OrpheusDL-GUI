"""Fetch ffmpeg once on Windows when the app finds none.

The release ZIP holds only the EXE and the in-app update swaps only the EXE,
so ffmpeg never reaches the app folder on its own. Without it nothing can be
converted and the Audible module cannot decrypt a book. When the app starts
and finds no ffmpeg, it downloads one pinned build from GitHub, checks size
and SHA-256 (:func:`hires.self_update.download`) and takes ``ffmpeg.exe`` out
of it into the app folder.

What this module may write in the app folder, and nothing else:
``ffmpeg.exe``, and in ``update/`` the download ``ffmpeg.zip``, the unpacked
``ffmpeg.exe.part`` (both removed again; what a killed app leaves there,
:func:`hires.self_update.cleanup_leftovers` removes on the next start) and
``ffmpeg-attempts`` (how often this build failed here).

To move to a newer build, change the five constants below together; size and
digest are the ones GitHub lists for the release asset.
"""

from __future__ import annotations

import os
import zipfile
from typing import Callable, Optional

from . import self_update as su
from . import update_check as uc

FFMPEG_VERSION = "9.1"
ARCHIVE_URL = (
    "https://github.com/GyanD/codexffmpeg/releases/download/"
    f"{FFMPEG_VERSION}/ffmpeg-{FFMPEG_VERSION}-essentials_build.zip"
)
ARCHIVE_SIZE = 119467219
ARCHIVE_SHA256 = "b9bbbb3acece000cbeec994f856649354e52c773807841e78908374b24d658fd"
ARCHIVE_ENTRY = f"ffmpeg-{FFMPEG_VERSION}-essentials_build/bin/ffmpeg.exe"

FFMPEG_EXE = "ffmpeg.exe"
ARCHIVE_NAME = "ffmpeg.zip"
ATTEMPTS_NAME = "ffmpeg-attempts"
#: A download that arrived but could not be installed is repeated on the next
#: start, 114 MB each time. After this many, only the manual steps are shown.
MAX_ATTEMPTS = 3
PROGRESS_STEP = 25  # percent between two progress lines


def extract_ffmpeg(zip_path: str, dest: str, entry_name: str = ARCHIVE_ENTRY,
                   part: Optional[str] = None) -> str:
    """Take ``ffmpeg.exe`` out of the archive, nothing else.

    Only the entry with exactly that name is read; a path inside the ZIP is
    never used to build a path on disk. Unpacked to ``part`` first (same drive
    as ``dest``), so ``dest`` is either the old file or the complete new one.
    """
    part = part or dest + ".part"
    try:
        with zipfile.ZipFile(zip_path) as archive:
            entry = next((i for i in archive.infolist() if i.filename == entry_name), None)
            if entry is None:
                raise su.UpdateError("the FFmpeg archive holds no ffmpeg.exe")
            if entry.file_size <= 0 or entry.file_size > su.MAX_EXE_BYTES:
                raise su.UpdateError("ffmpeg.exe in the archive has an implausible size")
            with archive.open(entry) as source:
                head = source.read(2)
                if head != b"MZ":
                    raise su.UpdateError("the file in the FFmpeg archive is not a Windows program")
                try:
                    out = open(part, "wb")
                except OSError as exc:
                    raise _not_written(exc) from None
                with out:
                    _write(out, head)
                    for block in iter(lambda: source.read(su.CHUNK), b""):
                        _write(out, block)
        try:
            os.replace(part, dest)
        except OSError as exc:
            raise _not_written(exc) from None
        return dest
    except su.UpdateError:
        su._remove(part)
        raise
    except (zipfile.BadZipFile, OSError, RuntimeError, EOFError) as exc:
        su._remove(part)
        raise su.UpdateError(f"the FFmpeg archive is damaged ({type(exc).__name__})") from None


def _not_written(exc: OSError) -> su.UpdateError:
    # Full disk, a virus scanner holding the file: not a damaged download.
    return su.UpdateError(f"ffmpeg.exe could not be written ({type(exc).__name__})")


def _write(out, block: bytes) -> None:
    try:
        out.write(block)
    except OSError as exc:
        raise _not_written(exc) from None


def install(
    app_dir: str,
    *,
    url: str = ARCHIVE_URL,
    size: int = ARCHIVE_SIZE,
    sha256: str = ARCHIVE_SHA256,
    entry_name: str = ARCHIVE_ENTRY,
    channel: uc.Channel = uc.GITHUB,
    progress: Optional[Callable[[int, int], None]] = None,
) -> str:
    """Download the pinned build and put ``ffmpeg.exe`` into ``app_dir``.

    Returns the path of ``ffmpeg.exe``; raises :class:`su.UpdateError` with a
    message for the user. A failed attempt leaves nothing behind.
    """
    problem = su.write_problem(app_dir)
    if problem:
        raise su.UpdateError(problem)
    archive = os.path.join(su.update_dir(app_dir), ARCHIVE_NAME)
    try:
        su.download(url, archive, size=size, sha256=sha256, channel=channel, progress=progress)
        return extract_ffmpeg(archive, os.path.join(app_dir, FFMPEG_EXE), entry_name,
                              part=os.path.join(su.update_dir(app_dir), FFMPEG_EXE + ".part"))
    finally:
        su._remove(archive)


def _attempts_path(app_dir: str) -> str:
    return os.path.join(su.update_dir(app_dir), ATTEMPTS_NAME)


def failed_attempts(app_dir: str) -> int:
    """How often a download of this build arrived here and was not installed."""
    try:
        with open(_attempts_path(app_dir), encoding="utf-8") as handle:
            version, _, count = handle.read().strip().partition(" ")
        return int(count) if version == FFMPEG_VERSION else 0
    except (OSError, ValueError):
        return 0


def _note_failed_attempt(app_dir: str) -> None:
    count = failed_attempts(app_dir) + 1
    try:
        os.makedirs(su.update_dir(app_dir), exist_ok=True)
        with open(_attempts_path(app_dir), "w", encoding="utf-8") as handle:
            handle.write(f"{FFMPEG_VERSION} {count}\n")
    except OSError:
        pass


def ensure(
    app_dir: str,
    say: Callable[[str], None],
    installer: Callable[..., str] = install,
    on_progress: Optional[Callable[[int, int], None]] = None,
) -> bool:
    """Install ffmpeg into ``app_dir`` and tell the user about it via ``say``.

    ``True`` when ``ffmpeg.exe`` is in place afterwards. Never raises: when it
    fails, the caller shows the manual install instructions instead.
    ``on_progress(done, total)`` gets every block of the download, for a
    progress bar; ``say`` only gets a line every PROGRESS_STEP percent.
    """
    if failed_attempts(app_dir) >= MAX_ATTEMPTS:
        say(f"FFmpeg not found. Installing it automatically failed {MAX_ATTEMPTS} times; please install it yourself.")
        return False
    megabytes = round(ARCHIVE_SIZE / (1024 * 1024))
    say(f"FFmpeg not found. Downloading it once ({megabytes} MB), downloads that need it work after that ...")
    last_shown = [0]
    received = [0]

    def progress(done: int, total: int) -> None:
        received[0] = done
        if on_progress is not None:
            try:
                on_progress(done, total)
            except Exception:
                pass  # a display problem must not cost the download
        percent = done * 100 // total if total else 0
        if percent >= last_shown[0] + PROGRESS_STEP and percent < 100:
            last_shown[0] = percent - percent % PROGRESS_STEP
            say(f"FFmpeg download: {last_shown[0]} %")

    try:
        installer(app_dir, progress=progress)
    except Exception as exc:  # never take the app down over a helper download
        reason = str(exc) if isinstance(exc, su.UpdateError) else type(exc).__name__
        # Being offline costs nothing and is tried again on every start. Only
        # attempts that already pulled data count towards MAX_ATTEMPTS.
        if received[0] > 0:
            _note_failed_attempt(app_dir)
        su.log(app_dir, f"ffmpeg {FFMPEG_VERSION}: not installed ({reason})")
        say(f"FFmpeg could not be installed automatically: {reason}")
        return False
    su._remove(_attempts_path(app_dir))
    su.log(app_dir, f"ffmpeg {FFMPEG_VERSION}: installed")
    say(f"FFmpeg {FFMPEG_VERSION} installed.")
    return True
