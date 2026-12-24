"""A track that is already there must survive a failed download (hires/existing_files.py).

The first half downloads with the real core (bascurtiz/OrpheusDL at CORE_COMMIT)
and gui.py's own download function into a temp folder, once with and once
without the protection. In CI a missing core or package is a failure; elsewhere
these tests skip.
"""

import ast
import json
import os
import shutil
import subprocess
import sys
import threading
import time
import types
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO))

from hires import core_imports, existing_files  # noqa: E402

CORE_REPO = "https://github.com/bascurtiz/OrpheusDL"
CORE_COMMIT = "b429eaf34bf6526e9e6ea97defbab705b495e622"
CORE_NEEDS = ("aiofiles", "aiohttp", "mutagen", "PIL", "requests", "tqdm")


# -- With the real core ------------------------------------------------------


@pytest.fixture(scope="module")
def core_folder(tmp_path_factory):
    for name in CORE_NEEDS:
        if os.environ.get("CORE_TESTS"):
            __import__(name)  # this CI job installs them; a skip would hide the check
        pytest.importorskip(name)
    folder = tmp_path_factory.mktemp("core") / "app"
    folder.mkdir()
    for args in (("init", "-q"), ("fetch", "-q", "--depth", "1", CORE_REPO, CORE_COMMIT), ("checkout", "-q", "FETCH_HEAD")):
        done = subprocess.run(["git", "-C", str(folder), *args], capture_output=True, text=True, timeout=120)
        if done.returncode:
            if os.environ.get("CI"):
                pytest.fail(f"git {args[0]}: {done.stderr}")
            pytest.skip(f"cannot get the core: {done.stderr}")
    return folder


def _run(*args, script="existing_files_run.py"):
    done = subprocess.run(
        [sys.executable, "-X", "utf8", str(REPO / "tests" / script), *map(str, args)],
        capture_output=True, text=True, encoding="utf-8", timeout=180,
    )
    assert done.returncode == 0, done.stdout[-1500:] + done.stderr[-3000:]
    return json.loads(done.stdout.strip().splitlines()[-1])


@pytest.fixture(scope="module")
def protected(core_folder, tmp_path_factory):
    return _run(core_folder, tmp_path_factory.mktemp("with"), "with")


@pytest.fixture(scope="module")
def unprotected(core_folder, tmp_path_factory):
    return _run(core_folder, tmp_path_factory.mktemp("without"), "without")


FAILED_DOWNLOADS = [
    "cut", "small", "page", "not_found", "forbidden", "not_found_without_page", "temp_file_broken", "retry_cut",
    "retry_cut_switch_off",
]


@pytest.mark.parametrize("case", FAILED_DOWNLOADS)
def test_a_failed_download_leaves_the_existing_file(protected, case):
    assert protected[case]["track"] == "old", protected[case]
    assert set(protected[case]["files"]) <= {"Song.mp3", "error.txt"}, "a part file was left behind"


@pytest.mark.parametrize("case", FAILED_DOWNLOADS)
def test_without_the_protection_the_existing_file_is_lost(unprotected, case):
    """Why this is needed; if this fails, the core has its own protection by now."""
    assert unprotected[case]["track"] != "old", unprotected[case]


@pytest.mark.parametrize("case", ["full", "temp_file", "retry_full", "switch_on_no_file"])
def test_a_complete_download_replaces_the_file(protected, case):
    assert protected[case]["track"] == "new", protected[case]
    assert set(protected[case]["files"]) <= {"Song.mp3", "error.txt"}


@pytest.mark.parametrize("case", ["switch_on", "setting_missing"])
def test_existing_files_are_skipped_without_loading(protected, case):
    assert protected[case]["result"] == "SKIPPED", protected[case]
    assert (protected[case]["track"], protected[case]["loaded"]) == ("old", 0)


def test_without_the_protection_the_switch_of_the_app_does_nothing(unprotected):
    assert (unprotected["switch_on"]["track"], unprotected["switch_on"]["loaded"]) == ("new", 1)


@pytest.mark.parametrize("case", ["no_file_cut", "no_file_not_found"])
def test_a_failed_first_download_leaves_no_broken_track(protected, case):
    """With the switch on, a half file would count as complete in the next run."""
    assert protected[case]["track"] == "none"


def test_the_message_names_the_status_but_not_the_address(protected):
    """The address can hold a token."""
    output = protected["not_found"]["output"]
    assert "status 404" in output and "127.0.0.1" not in output and "/missing" not in output


def _starts(core_folder, folder, mode):
    shutil.copytree(core_folder, folder / "app", ignore=shutil.ignore_patterns(".git"))
    return _run(folder / "app", mode, script="existing_files_starts.py")


@pytest.fixture(scope="module")
def starts(core_folder, tmp_path_factory):
    return _starts(core_folder, tmp_path_factory.mktemp("starts"), "with")


@pytest.mark.parametrize("name, on", [("on", True), ("off", False), ("fresh", False)])
def test_the_switch_survives_restarts(starts, name, on):
    """The core writes settings.json anew at every start, without the key of the app."""
    assert starts[name] == [{"shown": on, "skip": on, "note": False}] * len(starts[name])


def test_a_switch_that_is_gone_means_skip_from_then_on(starts):
    """The log says so once; from the next start on the app shows it as switched on."""
    assert starts["gone"] == [{"shown": False, "skip": True, "note": True}, {"shown": True, "skip": True, "note": False}]


def test_without_the_protection_the_switch_is_lost_at_the_second_start(core_folder, tmp_path):
    states = _starts(core_folder, tmp_path, "without")["on"]
    assert [state["shown"] for state in states] == [True, False, False]


# -- Without the core --------------------------------------------------------

OLD, NEW = b"old" * 50000, b"new" * 50000


class FakeCore(types.SimpleNamespace):
    """The parts of orpheus.music_downloader that install() wraps."""

    def __init__(self, fetch):
        class Downloader:
            def __init__(self, settings=None):
                self.global_settings = settings or {}

            def _skip_existing_files_enabled(self):
                return False

            def _prepare_track_download_path(self, track_location):
                os.remove(track_location)

            def _force_remove_track_file(self, track_location):
                os.remove(track_location)

            def _existing_file_is_stale(self, track_location, track_info):
                return track_info == "stale"

        super().__init__(Downloader=Downloader, download_file=fetch, shutil=shutil)
        existing_files.install(self)


@pytest.fixture
def track(tmp_path):
    path = tmp_path / "Song.flac"
    path.write_bytes(OLD)
    return path


def _writes(data, error=None):
    def fetch(url, file_location, **kwargs):
        Path(file_location).write_bytes(data)
        if error:
            raise error  # like gui.py's download_file, which leaves the half file
        return file_location
    return fetch


def test_a_half_file_of_the_apps_own_download_function_is_removed(track):
    core = FakeCore(_writes(NEW[:200000 // 2], ConnectionError("gone")))
    core.Downloader()._prepare_track_download_path(str(track))
    with pytest.raises(ConnectionError):
        core.download_file("u", str(track))
    assert track.read_bytes() == OLD
    assert [p.name for p in track.parent.iterdir()] == ["Song.flac"]


def test_the_old_file_stays_until_the_new_one_is_complete(track):
    seen = []

    def fetch(url, file_location, **kwargs):
        seen.append(track.read_bytes() == OLD)
        Path(file_location).write_bytes(NEW)
        seen.append(track.read_bytes() == OLD)
        return file_location

    core = FakeCore(fetch)
    core.Downloader()._prepare_track_download_path(str(track))
    assert core.download_file("u", str(track)) == str(track)
    assert seen == [True, True]
    assert track.read_bytes() == NEW


def test_a_file_that_cannot_be_replaced_stays(track, monkeypatch):
    core = FakeCore(_writes(NEW))
    core.Downloader()._prepare_track_download_path(str(track))

    def in_use(*_args):
        raise PermissionError("in use")

    monkeypatch.setattr(existing_files.os, "replace", in_use)
    with pytest.raises(PermissionError):
        core.download_file("u", str(track))
    assert track.read_bytes() == OLD
    assert [p.name for p in track.parent.iterdir()] == ["Song.flac"]


@pytest.mark.parametrize("start", [b"<!DOCTYPE html>", b"\r\n <HTML>", b"\xef\xbb\xbf<?xml ", b'{"error": '])
def test_a_page_is_no_track(track, start):
    core = FakeCore(_writes(start + NEW))
    core.Downloader()._prepare_track_download_path(str(track))
    with pytest.raises(OSError, match="page instead of the track"):
        core.download_file("u", str(track))
    assert track.read_bytes() == OLD


def test_the_status_counts_only_for_tracks(track):
    """The core does not catch every failed cover or booklet, so these stay as they are."""
    def fetch(url, file_location, **kwargs):
        existing_files.check_response(types.SimpleNamespace(status_code=404))
        Path(file_location).write_bytes(NEW)
        return file_location

    core = FakeCore(fetch)
    cover = track.with_name("cover.jpg")
    assert core.download_file("u", str(cover)) == str(cover)
    core.Downloader()._prepare_track_download_path(str(track))
    with pytest.raises(OSError, match="status 404"):
        core.download_file("u", str(track))
    assert core.download_file("u", str(cover)) == str(cover), "the check must end with the track"


def test_parts_of_a_closed_app_are_removed_later(track):
    """Only our own names, and only when no running download can own them."""
    names = {".~0123abcd.part": True, ".~4567abcd.part": False, "Song.part": True, ".~0123abcd.part.flac": True}
    for name, old in names.items():
        path = track.with_name(name)
        path.write_bytes(b"x")
        if old:
            os.utime(path, (time.time() - 90000,) * 2)
    core = FakeCore(_writes(NEW))
    core.Downloader()._prepare_track_download_path(str(track))
    core.download_file("u", str(track))
    assert sorted(p.name for p in track.parent.iterdir()) == sorted(
        {"Song.flac", ".~4567abcd.part", "Song.part", ".~0123abcd.part.flac"})


def test_a_running_part_is_kept_whatever_its_date(track):
    """A module can deliver a file with an old date; another thread must not clean it up."""
    def fetch(url, file_location, **kwargs):
        Path(file_location).write_bytes(NEW)
        os.utime(file_location, (time.time() - 90000,) * 2)
        existing_files._remove_old_parts(str(track.parent))
        return file_location

    core = FakeCore(fetch)
    core.Downloader()._prepare_track_download_path(str(track))
    core.download_file("u", str(track))
    assert track.read_bytes() == NEW
    assert not existing_files._running_parts


def test_covers_and_other_files_are_loaded_as_before(track):
    """Only the track the core has just prepared, and only once."""
    calls = []

    def fetch(url, file_location, **kwargs):
        calls.append((file_location, kwargs))
        return file_location

    core = FakeCore(fetch)
    cover = str(track.with_name("cover.jpg"))
    core.download_file("u", cover, skip_if_exists=True)
    core.Downloader()._prepare_track_download_path(str(track))
    core.download_file("u", cover)
    assert calls == [(cover, {"skip_if_exists": True}), (cover, {})]


def test_another_thread_does_not_take_over_the_track(track):
    core = FakeCore(_writes(NEW))
    thread = threading.Thread(target=core.Downloader()._prepare_track_download_path, args=(str(track),))
    thread.start()
    thread.join()
    assert not existing_files._take_track(str(track))


def test_moves_elsewhere_are_not_touched(track, tmp_path):
    core = FakeCore(_writes(NEW))
    target = tmp_path / "other.bin"
    core.shutil.move(str(track), str(target))
    assert target.read_bytes() == OLD and not track.exists()
    assert core.shutil.copy2 is shutil.copy2


def test_a_retry_loads_again_but_keeps_the_file_until_then(track):
    downloader = FakeCore(_writes(NEW)).Downloader()
    assert not downloader._existing_file_is_stale(str(track), None)
    downloader._force_remove_track_file(str(track))
    assert track.read_bytes() == OLD
    assert downloader._existing_file_is_stale(str(track), None)
    assert downloader._existing_file_is_stale("elsewhere.flac", "stale"), "the core's own check still counts"


def test_a_retry_wish_ends_with_its_download(track):
    core = FakeCore(_writes(NEW))
    downloader = core.Downloader()
    downloader._force_remove_track_file(str(track))
    downloader._prepare_track_download_path(str(track))
    assert core.download_file("u", str(track), skip_if_exists=True) == str(track)
    assert not downloader._existing_file_is_stale(str(track), None)


@pytest.mark.parametrize("settings, skip", [
    ({"advanced": {"ignore_existing_files": True}, "general": {}}, True),
    ({"general": {"ignore_existing_files": True}, "advanced": {"ignore_existing_files": False}}, False),
    ({"general": {"ignore_existing_files": True}, "advanced": {}}, True),
    ({"general": {"ignore_existing_files": False}, "advanced": {}}, True),
    ({"general": {"ignore_existing_files": False}, "advanced": {"ignore_existing_files": True}}, True),
    ({"advanced": {"ignore_existing_files": False}, "general": {}}, False),
    ({"advanced": {}, "general": {}}, True),
    ({"elsewhere": {"ignore_existing_files": False}}, True),
    ({}, True),
    (None, True),
])
def test_the_choice_in_the_app_counts_and_its_absence_means_skip(settings, skip):
    assert existing_files.skip_existing(settings) is skip


def test_a_filled_in_default_does_not_count_as_the_users_choice():
    downloader = {"general": {}, "advanced": {"ignore_existing_files": False}}
    assert existing_files.apply_switch(downloader, {"advanced": {}})
    assert existing_files.skip_existing(downloader)
    assert existing_files.apply_switch(downloader, {"general": {"ignore_existing_files": False}}), "only the core's default"
    assert existing_files.skip_existing(downloader)
    assert existing_files.apply_switch(downloader, {"advanced": {"ignore_existing_files": False}}) == ""
    assert not existing_files.skip_existing(downloader)


def _fake_orpheus(settings, defaults):
    class Orpheus:
        def __init__(self):
            self.settings, self.default_global_settings, self.calls = settings, defaults, 0

        def update_module_storage(self):
            self.calls += 1

    existing_files.keep_switch(Orpheus)
    existing_files.keep_switch(Orpheus)
    orpheus = Orpheus()
    orpheus.update_module_storage()
    assert orpheus.calls == 1
    return orpheus.default_global_settings


@pytest.mark.parametrize("stored, value", [
    ({"advanced": {"ignore_existing_files": True}}, True),
    ({"advanced": {"ignore_existing_files": False}}, False),
    ({"advanced": {}, "general": {"ignore_existing_files": False}}, True),
    ({}, True),
])
def test_the_core_learns_the_setting_before_it_writes(stored, value):
    defaults = {"general": {"ignore_existing_files": False, "other": 1}, "advanced": {"debug_mode": False}}
    assert _fake_orpheus({"global": stored}, defaults) == {
        "general": {"ignore_existing_files": False, "other": 1},
        "advanced": {"debug_mode": False, "ignore_existing_files": value},
    }


@pytest.mark.parametrize("settings", [{}, None])
def test_a_start_without_settings_works(settings):
    """The older core knows the key under advanced only; it gets no second one."""
    assert _fake_orpheus(settings, {"general": {}, "advanced": {"ignore_existing_files": False}}) == {
        "general": {}, "advanced": {"ignore_existing_files": True}}


# -- Wiring ------------------------------------------------------------------


def test_gui_keeps_the_switch_wherever_it_starts_the_core():
    source = (REPO / "gui.py").read_text(encoding="utf-8")
    assert source.index("existing_files.keep_switch(_Orpheus)") < source.index("        Orpheus = _Orpheus\n")
    assert source.index("existing_files.keep_switch(Orpheus)") < source.index("orpheus_subprocess = Orpheus()")
    merged = source.index("downloader_settings[section_key] = fresh_section if fresh_section else default_section")
    applied = source.index("existing_files.apply_switch(downloader_settings, fresh_global_settings)")
    assert merged < applied < source.index(" Downloader(settings=")


def test_gui_installs_the_protection_before_every_download():
    """Outside any try of its own: if it fails, no download starts."""
    source = (REPO / "gui.py").read_text(encoding="utf-8")
    assert source.count(" Downloader(settings=") == 1
    before = source[:source.index(" Downloader(settings=")].splitlines()
    assert before[-2] == "        existing_files.install(sys.modules[Downloader.__module__])"


@pytest.mark.parametrize("name", ["_prepare_track_download_path", "_skip_existing_files_enabled"])
def test_a_core_that_cannot_be_wrapped_is_refused(name):
    downloader = type("Downloader", (), {n: None for n in existing_files.DOWNLOADER_HOOKS if n != name})
    core = types.SimpleNamespace(Downloader=downloader, download_file=lambda: None, shutil=shutil)
    with pytest.raises(RuntimeError, match=f"Download not started.*{name}"):
        existing_files.install(core)


def test_an_older_core_without_retries_is_accepted():
    """The core of release v2.0.3-hires.17 (d8f339e)."""
    names = [n for n in existing_files.DOWNLOADER_HOOKS if n != "_force_remove_track_file"]
    downloader = type("Downloader", (), dict.fromkeys(names))
    existing_files.install(types.SimpleNamespace(Downloader=downloader, download_file=lambda: None, shutil=shutil))
    assert downloader._keeps_existing


def test_gui_loads_tracks_only_through_download_track():
    """The core's _download_track_async is not protected, so it must stay unused."""
    source = (REPO / "gui.py").read_text(encoding="utf-8")
    assert "Downloader._concurrent_download_tracks = cancellable_concurrent_download_tracks" in source
    assert "_download_track_async" not in source
    calls = [n for n in ast.walk(ast.parse(source)) if isinstance(n, ast.Call)
             and isinstance(n.func, ast.Attribute) and n.func.attr == "_original_concurrent_download_tracks"]
    assert calls == []


def test_the_release_build_stops_if_the_core_lacks_a_wrapped_name():
    core = types.SimpleNamespace(Downloader=type("Downloader", (), {}), shutil=shutil)
    missing = existing_files.missing_hooks(core)
    assert "Downloader._prepare_track_download_path" in missing and "download_file" in missing
    assert "shutil" not in missing


def test_core_imports_reports_missing_protection(tmp_path, monkeypatch, capsys):
    (tmp_path / "gui.py").write_text("", encoding="utf-8")
    fake = types.SimpleNamespace(Downloader=type("Downloader", (), {}), shutil=shutil)
    monkeypatch.setitem(sys.modules, "orpheus", types.SimpleNamespace(music_downloader=fake))
    monkeypatch.setitem(sys.modules, "orpheus.music_downloader", fake)
    monkeypatch.setitem(sys.modules, "orpheus.core", types.SimpleNamespace(Orpheus=type("Orpheus", (), {})))
    monkeypatch.setattr(sys, "path", list(sys.path))
    assert core_imports.main(["core_imports", str(tmp_path)]) == 1
    output = capsys.readouterr().out
    assert "orpheus.music_downloader: Downloader._prepare_track_download_path" in output
    assert "orpheus.core: Orpheus.update_module_storage" in output
