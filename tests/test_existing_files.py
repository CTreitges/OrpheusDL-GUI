"""A track that is already there must survive a failed download (hires/existing_files.py).

The first half downloads with the real core (bascurtiz/OrpheusDL at CORE_COMMIT)
into a temp folder, once with and once without the protection. In CI a missing
core or package is a failure; elsewhere these tests skip.
"""

import ast
import json
import os
import shutil
import subprocess
import sys
import threading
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


def _run(core_folder, work, mode):
    done = subprocess.run(
        [sys.executable, "-X", "utf8", str(REPO / "tests" / "existing_files_run.py"), str(core_folder), str(work), mode],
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


FAILED_DOWNLOADS = ["cut", "small", "not_found", "temp_file_broken", "retry_cut", "retry_cut_switch_off"]


@pytest.mark.parametrize("case", FAILED_DOWNLOADS)
def test_a_failed_download_leaves_the_existing_file(protected, case):
    assert protected[case]["track"] == "old", protected[case]
    assert set(protected[case]["files"]) <= {"Song.mp3", "error.txt"}, "a part file was left behind"


@pytest.mark.parametrize("case", FAILED_DOWNLOADS)
def test_the_core_alone_loses_the_existing_file(unprotected, case):
    """Why this is needed; if this fails, the core has its own protection by now."""
    assert unprotected[case]["track"] == "none", unprotected[case]


@pytest.mark.parametrize("case", ["full", "temp_file", "retry_full", "switch_on_no_file"])
def test_a_complete_download_replaces_the_file(protected, case):
    assert protected[case]["track"] == "new", protected[case]
    assert set(protected[case]["files"]) <= {"Song.mp3", "error.txt"}


@pytest.mark.parametrize("case", ["switch_on", "setting_missing"])
def test_existing_files_are_skipped_without_loading(protected, case):
    assert protected[case]["result"] == "SKIPPED", protected[case]
    assert (protected[case]["track"], protected[case]["loaded"]) == ("old", 0)


def test_the_core_alone_ignores_the_switch_of_the_app(unprotected):
    assert (unprotected["switch_on"]["track"], unprotected["switch_on"]["loaded"]) == ("new", 1)


def test_a_failed_first_download_leaves_no_broken_track(protected):
    """With the switch on, a half file would count as complete in the next run."""
    assert protected["no_file_cut"]["track"] == "none"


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
    ({"general": {"ignore_existing_files": True}, "advanced": {"ignore_existing_files": False}}, True),
    ({"advanced": {"ignore_existing_files": False}, "general": {}}, False),
    ({"advanced": {}, "general": {}}, True),
    ({"elsewhere": {"ignore_existing_files": False}}, True),
    ({}, True),
    (None, True),
])
def test_the_switch_counts_wherever_it_is_and_its_absence_means_skip(settings, skip):
    assert existing_files.skip_existing(settings) is skip


# -- Wiring ------------------------------------------------------------------


def test_gui_installs_the_protection_after_its_own_download_function():
    source = (REPO / "gui.py").read_text(encoding="utf-8")
    own = source.index("_loaded_core.download_file = cancellable_download_file")
    assert source.index("existing_files.install(_core_downloader)") > own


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
    monkeypatch.setattr(sys, "path", list(sys.path))
    assert core_imports.main(["core_imports", str(tmp_path)]) == 1
    assert "orpheus.music_downloader: Downloader._prepare_track_download_path" in capsys.readouterr().out
