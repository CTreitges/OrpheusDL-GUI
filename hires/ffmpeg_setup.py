"""Fetch ffmpeg once on Windows when the app finds none.

The release ZIP holds only the EXE and the in-app update swaps only the EXE,
so ffmpeg never reaches the app folder on its own. Without it nothing can be
converted and the Audible module cannot decrypt a book. When the app starts
and finds no ffmpeg, it downloads one pinned build from GitHub, checks size
and SHA-256 (:func:`hires.self_update.download`) and takes ``ffmpeg.exe`` out
of it into the app folder.

What this module may write in the app folder, and nothing else:
``ffmpeg.exe`` and ``update/ffmpeg.zip`` (removed again when done).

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
PROGRESS_STEP = 25  # percent between two progress lines


def extract_ffmpeg(zip_path: str, dest: str, entry_name: str = ARCHIVE_ENTRY) -> str:
    """Take ``ffmpeg.exe`` out of the archive, nothing else.

    Only the entry with exactly that name is read; a path inside the ZIP is
    never used to build a path on disk.
    """
    part = dest + ".part"
    try:
        with zipfile.ZipFile(zip_path) as archive:
            entry = next((i for i in archive.infolist() if i.filename == entry_name), None)
            if entry is None:
                raise su.UpdateError("the FFmpeg archive holds no ffmpeg.exe")
            if entry.file_size <= 0 or entry.file_size > su.MAX_EXE_BYTES:
                raise su.UpdateError("ffmpeg.exe in the archive has an implausible size")
            with archive.open(entry) as source, open(part, "wb") as out:
                head = source.read(2)
                if head != b"MZ":
                    raise su.UpdateError("the file in the FFmpeg archive is not a Windows program")
                out.write(head)
                for block in iter(lambda: source.read(su.CHUNK), b""):
                    out.write(block)
        os.replace(part, dest)
        return dest
    except su.UpdateError:
        su._remove(part)
        raise
    except (zipfile.BadZipFile, OSError, RuntimeError, EOFError) as exc:
        su._remove(part)
        raise su.UpdateError(f"the FFmpeg archive is damaged ({type(exc).__name__})") from None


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
        return extract_ffmpeg(archive, os.path.join(app_dir, FFMPEG_EXE), entry_name)
    finally:
        su._remove(archive)


def ensure(app_dir: str, say: Callable[[str], None], installer: Callable[..., str] = install) -> bool:
    """Install ffmpeg into ``app_dir`` and tell the user about it via ``say``.

    ``True`` when ``ffmpeg.exe`` is in place afterwards. Never raises: when it
    fails, the caller shows the manual install instructions instead.
    """
    megabytes = round(ARCHIVE_SIZE / (1024 * 1024))
    say(f"FFmpeg not found. Downloading it once ({megabytes} MB), downloads that need it work after that ...")
    last_shown = [0]

    def progress(done: int, total: int) -> None:
        percent = done * 100 // total if total else 0
        if percent >= last_shown[0] + PROGRESS_STEP and percent < 100:
            last_shown[0] = percent - percent % PROGRESS_STEP
            say(f"FFmpeg download: {last_shown[0]} %")

    try:
        installer(app_dir, progress=progress)
    except su.UpdateError as exc:
        su.log(app_dir, f"ffmpeg {FFMPEG_VERSION}: not installed ({exc})")
        say(f"FFmpeg could not be installed automatically: {exc}")
        return False
    except Exception as exc:  # never take the app down over a helper download
        su.log(app_dir, f"ffmpeg {FFMPEG_VERSION}: not installed ({type(exc).__name__})")
        say(f"FFmpeg could not be installed automatically ({type(exc).__name__})")
        return False
    su.log(app_dir, f"ffmpeg {FFMPEG_VERSION}: installed")
    say(f"FFmpeg {FFMPEG_VERSION} installed.")
    return True
