"""Never lose a track that is already there: load first, then replace.

Before every download the core deletes the file it is about to load again
(``Downloader._prepare_track_download_path``). If the download then fails, the
music is gone. Two things made that worse with the current core:

- It reads the setting "Ignore Existing Files" from ``general`` (since OrpheusDL
  4dbf612, 2026-08-20). The app keeps it under ``advanced``, so the switch did
  nothing and every existing file was deleted and loaded again. The core also
  drops the app's key from settings.json at every start (:func:`keep_switch`).
- On a retry it deletes the file even with the setting on.

The core is not part of this repo, so gui.py calls :func:`install` before every
download. It wraps the core, or raises, and then nothing is downloaded:

- A track is loaded into a ``.part`` file next to its target. Only the complete
  file replaces the old one; if anything fails, the old one stays untouched.
- An error page is no track, however large it is (:func:`check_response`).
- The setting counts wherever it is stored. If it is nowhere, files are skipped:
  a setting that moves again must not cost music.

Only ``download_track`` is covered. The core's own parallel download
(``_download_track_async``) is not used here, gui.py replaces it.
"""

from __future__ import annotations

import json
import os
import re
import shutil
import threading
import time
import uuid

SETTING = "ignore_existing_files"
#: The core throws away smaller tracks as broken, after they replaced the old file.
MIN_TRACK_SIZE = 100 * 1024

#: What install() wraps. hires/core_imports.py stops the release build if the core lacks one.
DOWNLOADER_HOOKS = ("_skip_existing_files_enabled", "_prepare_track_download_path", "_force_remove_track_file")
MODULE_HOOKS = ("download_file", "shutil")
#: Only newer cores have this one (retries, since 413ef77), so an older core works without it.
NEWER_HOOKS = ("Downloader._force_remove_track_file",)

_PART_NAME = re.compile(r"\.~[0-9a-f]{8}\.part")
_PART_LEFT_AFTER = 24 * 60 * 60
#: How error pages start; no audio file does.
_PAGE_STARTS = (b"<!doctype", b"<html", b"<?xml", b"{")

# One track is handled by one thread from start to end.
_state = threading.local()


def _key(path) -> str:
    return os.path.normcase(os.path.abspath(path))


def stored_switch(settings) -> bool | None:
    """The setting from the "global" part of the settings; None if no section has it."""
    values = [
        section[SETTING]
        for section in ((settings or {}).get("general"), (settings or {}).get("advanced"))
        if isinstance(section, dict) and SETTING in section
    ]
    return any(map(bool, values)) if values else None


def skip_existing(settings) -> bool:
    """Whether existing files are skipped; yes if no section has the setting."""
    return stored_switch(settings) is not False


def apply_switch(downloader_settings, stored_settings) -> str:
    """Give the downloader the stored setting instead of a filled-in default.

    Returns a note for the user if it is stored nowhere, else "".
    """
    value = stored_switch(stored_settings)
    for section in ("general", "advanced"):
        if isinstance(downloader_settings.get(section), dict):
            downloader_settings[section].pop(SETTING, None)
    if value is None:
        return (
            'The setting "Ignore Existing Files" is missing, so existing files are skipped. '
            "Save the settings once to choose."
        )
    downloader_settings.setdefault("advanced", {})[SETTING] = value
    return ""


def _read_json(path):
    with open(path, encoding="utf-8") as handle:
        return json.load(handle)


def keep_switch(orpheus_class) -> None:
    """Keep the app's setting in settings.json. Safe to call again.

    At every start the core writes the file anew with only the keys it knows.
    """
    original = orpheus_class.update_module_storage
    if getattr(original, "_keeps_switch", False):
        return

    def update_module_storage(self, *args, **kwargs):
        path = self.settings_location
        try:
            value = stored_switch(_read_json(path).get("global"))
        except (OSError, ValueError, AttributeError):
            value = None
        result = original(self, *args, **kwargs)
        if value is None:
            return result
        try:
            settings = _read_json(path)
            advanced = settings["global"].setdefault("advanced", {})
            if advanced.get(SETTING) is not value:
                advanced[SETTING] = value
                new = f"{path}.new"
                with open(new, "w", encoding="utf-8") as handle:
                    json.dump(settings, handle, indent=4)
                os.replace(new, path)
        except (OSError, ValueError, KeyError, AttributeError) as exc:
            print(f'[Settings] Could not keep "Ignore Existing Files": {exc}')
        return result

    update_module_storage._keeps_switch = True
    orpheus_class.update_module_storage = update_module_storage


def missing_hooks(core) -> list[str]:
    """Names install() needs that this core does not have."""
    downloader = getattr(core, "Downloader", None)
    return [f"Downloader.{name}" for name in DOWNLOADER_HOOKS if not hasattr(downloader, name)] + [
        name for name in MODULE_HOOKS if not hasattr(core, name)
    ]


def check_response(response) -> None:
    """Raise if the server did not answer with the track; other files are not checked.

    Called by gui.py's download function. Without the address in the text: it can
    hold a token.
    """
    if getattr(_state, "loading", False) and response.status_code >= 400:
        raise OSError(f"The server answered with status {response.status_code}")


def _is_page(path) -> bool:
    with open(path, "rb") as handle:
        return handle.read(256).lstrip(b"\xef\xbb\xbf \t\r\n").lower().startswith(_PAGE_STARTS)


def _remove_old_parts(folder) -> None:
    """Parts that stayed when the app was closed during a download."""
    try:
        with os.scandir(folder) as entries:
            old = [e.path for e in entries if _PART_NAME.fullmatch(e.name) and e.is_file(follow_symlinks=False)
                   and time.time() - e.stat(follow_symlinks=False).st_mtime > _PART_LEFT_AFTER]
        for path in old:
            os.remove(path)
    except OSError:
        pass


def _load_and_replace(target, load):
    """Let ``load`` fill a file next to ``target``, then put it in place."""
    folder = os.path.dirname(os.path.abspath(target))
    _remove_old_parts(folder)
    part = os.path.join(folder, f".~{uuid.uuid4().hex[:8]}.part")
    _state.loading = True
    try:
        if not load(part):
            return None
        if _is_page(part):
            raise OSError("The server sent a page instead of the track")
        size = os.path.getsize(part)
        if size < MIN_TRACK_SIZE and os.path.isfile(target):
            raise OSError(f"The new file is too small ({size:,} bytes), the existing file stays")
        os.replace(part, target)
        return target
    finally:
        _state.loading = False
        if os.path.isfile(part):
            try:
                os.remove(part)
            except OSError:
                pass


class _Shutil:
    """The core's ``shutil``; only a move onto the current track goes through a .part file."""

    def __getattr__(self, name):
        return getattr(shutil, name)

    @staticmethod
    def move(source, target, *args, **kwargs):
        if _take_track(target):
            return _load_and_replace(target, lambda part: shutil.move(source, part, *args, **kwargs))
        return shutil.move(source, target, *args, **kwargs)


def _take_track(path) -> bool:
    """True once for the track the core has just prepared in this thread."""
    if getattr(_state, "track", None) != _key(path):
        return False
    _state.track = None
    return True


def _wants_again(path) -> bool:
    return getattr(_state, "again", None) == _key(path)


def install(core) -> None:
    """Wrap the module ``orpheus.music_downloader``. Safe to call again.

    Raises RuntimeError if this core cannot be wrapped: better no download than
    one that deletes music.
    """
    missing = [name for name in missing_hooks(core) if name not in NEWER_HOOKS]
    if missing:
        raise RuntimeError(
            "Download not started: this version of the OrpheusDL core could delete existing files "
            f"(missing: {', '.join(missing)})."
        )
    downloader = core.Downloader

    if not getattr(core.download_file, "_keeps_existing", False):
        original_download = core.download_file

        def download_file(url, file_location, *args, **kwargs):
            if not _take_track(file_location):
                return original_download(url, file_location, *args, **kwargs)
            again = _wants_again(file_location)
            _state.again = None
            if kwargs.get("skip_if_exists") and not again and os.path.isfile(file_location):
                return None  # like the core
            kwargs["skip_if_exists"] = False
            return _load_and_replace(file_location, lambda part: original_download(url, part, *args, **kwargs))

        download_file._keeps_existing = True
        core.download_file = download_file

    if not isinstance(core.shutil, _Shutil):
        core.shutil = _Shutil()

    if getattr(downloader, "_keeps_existing", False):
        return
    downloader._keeps_existing = True
    original_stale = getattr(downloader, "_existing_file_is_stale", None)

    def _skip_existing_files_enabled(self):
        return skip_existing(self.global_settings)

    def _prepare_track_download_path(self, track_location):
        if track_location:
            _state.track = _key(track_location)

    def _force_remove_track_file(self, track_location):
        """The core wants this track fresh: load it again, but keep the file until then."""
        if track_location:
            _state.again = _key(track_location)

    def _existing_file_is_stale(self, track_location, track_info):
        if track_location and _wants_again(track_location):
            return True  # else the core would skip the file it wants to load again
        return original_stale(self, track_location, track_info) if original_stale else False

    downloader._skip_existing_files_enabled = _skip_existing_files_enabled
    downloader._prepare_track_download_path = _prepare_track_download_path
    downloader._force_remove_track_file = _force_remove_track_file
    downloader._existing_file_is_stale = _existing_file_is_stale
