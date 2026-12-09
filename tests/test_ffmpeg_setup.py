"""ffmpeg fetched once on Windows when the app finds none (hires/ffmpeg_setup.py).

The download itself is hires.self_update.download (tests/test_self_update.py);
here: the right file comes out of the archive, a failed attempt leaves nothing
behind, the user is told what happens, and gui.py really calls it on start.
"""

from __future__ import annotations

import ast
import hashlib
import io
import os
import queue
import re
import sys
import types
import zipfile
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
sys.path.insert(0, str(Path(__file__).resolve().parent))

from fake_github import FakeGitHub  # noqa: E402
from hires import ffmpeg_setup as fs  # noqa: E402
from hires import self_update as su  # noqa: E402
from hires import update_check as uc  # noqa: E402

REPO = Path(__file__).resolve().parents[1]
GUI_PY = REPO / "gui.py"
FFMPEG_BYTES = b"MZ ffmpeg " + b"f" * 5000
ASSET_PATH = "/GyanD/codexffmpeg/releases/download/9.1/ffmpeg.zip"


def make_archive(entries: dict) -> bytes:
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w", zipfile.ZIP_DEFLATED) as archive:
        for name, data in entries.items():
            archive.writestr(name, data)
    return buffer.getvalue()


def good_archive() -> bytes:
    return make_archive({
        fs.ARCHIVE_ENTRY: FFMPEG_BYTES,
        fs.ARCHIVE_ENTRY.replace("ffmpeg.exe", "ffprobe.exe"): b"MZ ffprobe",
        "ffmpeg.exe": b"MZ wrong place",
    })


def install_from(gh: FakeGitHub, app_dir: Path, payload: bytes, **overrides):
    gh.routes[ASSET_PATH] = (200, {"Content-Type": "application/zip"}, payload)
    kwargs = dict(
        url=gh.base + ASSET_PATH,
        size=len(payload),
        sha256=hashlib.sha256(payload).hexdigest(),
        channel=uc.channel_from_env({uc.TEST_SERVER_ENV: gh.base}),
    )
    kwargs.update(overrides)
    return fs.install(str(app_dir), **kwargs)


def files_in(app_dir: Path) -> list:
    return sorted(p.relative_to(app_dir).as_posix() for p in app_dir.rglob("*") if p.is_file())


# -- the pinned build ---------------------------------------------------------

class TestPinnedBuild:
    def test_it_is_one_exact_file_from_github(self):
        assert fs.ARCHIVE_URL.startswith("https://github.com/GyanD/codexffmpeg/releases/download/")
        assert uc.url_allowed(fs.ARCHIVE_URL, uc.GITHUB)
        assert re.fullmatch(r"[0-9a-f]{64}", fs.ARCHIVE_SHA256)
        assert fs.ARCHIVE_SIZE > 10 * 1024 * 1024

    def test_url_and_entry_name_follow_the_version(self):
        # A new version changed in one place only must not fetch the old file.
        assert f"/{fs.FFMPEG_VERSION}/ffmpeg-{fs.FFMPEG_VERSION}-" in fs.ARCHIVE_URL
        assert fs.ARCHIVE_ENTRY == f"ffmpeg-{fs.FFMPEG_VERSION}-essentials_build/bin/ffmpeg.exe"


# -- install ------------------------------------------------------------------

class TestInstall:
    def test_ffmpeg_lands_in_the_app_folder_and_nothing_else(self, tmp_path):
        with FakeGitHub() as gh:
            dest = install_from(gh, tmp_path, good_archive())
        assert dest == str(tmp_path / "ffmpeg.exe")
        assert (tmp_path / "ffmpeg.exe").read_bytes() == FFMPEG_BYTES
        assert files_in(tmp_path) == ["ffmpeg.exe"]

    def test_progress_is_reported(self, tmp_path):
        payload = good_archive()
        seen = []
        with FakeGitHub() as gh:
            install_from(gh, tmp_path, payload, progress=lambda done, total: seen.append((done, total)))
        assert seen[-1] == (len(payload), len(payload))

    def test_a_file_that_is_not_the_pinned_one_is_never_unpacked(self, tmp_path):
        with FakeGitHub() as gh:
            with pytest.raises(su.UpdateError, match="checksum mismatch"):
                install_from(gh, tmp_path, good_archive(), sha256="0" * 64)
        assert files_in(tmp_path) == []

    def test_archive_without_ffmpeg_leaves_nothing(self, tmp_path):
        payload = make_archive({"ffmpeg.exe": FFMPEG_BYTES, "other/bin/ffmpeg.exe": FFMPEG_BYTES})
        with FakeGitHub() as gh:
            with pytest.raises(su.UpdateError, match="holds no ffmpeg.exe"):
                install_from(gh, tmp_path, payload)
        assert files_in(tmp_path) == []

    def test_entry_that_is_no_windows_program_is_refused(self, tmp_path):
        payload = make_archive({fs.ARCHIVE_ENTRY: b"#!/bin/sh\necho no"})
        with FakeGitHub() as gh:
            with pytest.raises(su.UpdateError, match="not a Windows program"):
                install_from(gh, tmp_path, payload)
        assert files_in(tmp_path) == []

    def test_damaged_archive_leaves_nothing(self, tmp_path):
        with FakeGitHub() as gh:
            with pytest.raises(su.UpdateError, match="damaged"):
                install_from(gh, tmp_path, b"this is no zip file at all")
        assert files_in(tmp_path) == []

    def test_server_error_leaves_nothing(self, tmp_path):
        with FakeGitHub() as gh:
            with pytest.raises(su.UpdateError, match="HTTP 404"):
                fs.install(str(tmp_path), url=gh.base + "/missing.zip", size=5, sha256="0" * 64,
                           channel=uc.channel_from_env({uc.TEST_SERVER_ENV: gh.base}))
        assert files_in(tmp_path) == []

    def test_an_existing_ffmpeg_survives_a_failed_attempt(self, tmp_path):
        (tmp_path / "ffmpeg.exe").write_bytes(b"MZ the user's own")
        with FakeGitHub() as gh:
            with pytest.raises(su.UpdateError):
                install_from(gh, tmp_path, make_archive({"nothing": b"x"}))
        assert (tmp_path / "ffmpeg.exe").read_bytes() == b"MZ the user's own"


    def test_a_disk_problem_is_not_called_a_damaged_download(self, tmp_path):
        """A file that cannot be put in place (scanner, full disk) says so."""
        (tmp_path / "ffmpeg.exe").mkdir()  # nothing can be renamed onto a folder
        with FakeGitHub() as gh:
            with pytest.raises(su.UpdateError, match="could not be written"):
                install_from(gh, tmp_path, good_archive())
        assert files_in(tmp_path) == []

    def test_unpacking_never_puts_a_part_file_next_to_the_program(self, tmp_path, monkeypatch):
        seen = []
        real_replace = os.replace

        def spy(src, dst):
            seen.append((Path(src).relative_to(tmp_path).as_posix(), files_in(tmp_path)))
            return real_replace(src, dst)

        monkeypatch.setattr(fs.os, "replace", spy)
        with FakeGitHub() as gh:
            install_from(gh, tmp_path, good_archive())
        # the last rename is the unpacked program: it waited in update/
        assert seen[-1] == ("update/ffmpeg.exe.part", ["update/ffmpeg.exe.part", "update/ffmpeg.zip"])

    def test_what_a_killed_app_leaves_is_removed_on_the_next_start(self, tmp_path):
        update = tmp_path / "update"
        update.mkdir()
        for name in ("ffmpeg.exe.part", "ffmpeg.zip", "ffmpeg.zip.part"):
            (update / name).write_bytes(b"half")
        su.cleanup_leftovers(str(tmp_path))
        assert files_in(tmp_path) == []

    def test_part_file_in_a_missing_folder_is_a_write_error(self, tmp_path):
        archive = tmp_path / "a.zip"
        archive.write_bytes(good_archive())
        with pytest.raises(su.UpdateError, match="could not be written"):
            fs.extract_ffmpeg(str(archive), str(tmp_path / "ffmpeg.exe"),
                              part=str(tmp_path / "missing" / "ffmpeg.exe.part"))
        assert files_in(tmp_path) == ["a.zip"]


# -- ensure: what the user sees -----------------------------------------------

class TestEnsure:
    def test_success_is_announced_and_logged(self, tmp_path):
        said = []

        def installer(app_dir, progress):
            for done in (10, 30, 55, 80, 100):
                progress(done, 100)
            return os.path.join(app_dir, "ffmpeg.exe")

        assert fs.ensure(str(tmp_path), said.append, installer) is True
        assert "Downloading it once" in said[0]
        assert said[1:-1] == ["FFmpeg download: 25 %", "FFmpeg download: 50 %", "FFmpeg download: 75 %"]
        assert said[-1] == f"FFmpeg {fs.FFMPEG_VERSION} installed."
        assert "installed" in (tmp_path / "update" / "update.log").read_text(encoding="utf-8")

    def test_every_block_reaches_the_progress_bar(self, tmp_path):
        """The log gets a line every 25 %, the bar gets every block."""
        said, blocks = [], []

        def installer(app_dir, progress):
            for done in (1, 2, 3, 50, 100):
                progress(done, 100)

        assert fs.ensure(str(tmp_path), said.append, installer,
                         on_progress=lambda done, total: blocks.append((done, total))) is True
        assert blocks == [(1, 100), (2, 100), (3, 100), (50, 100), (100, 100)]
        assert [line for line in said if "download:" in line] == ["FFmpeg download: 50 %"]

    def test_a_broken_progress_bar_does_not_cost_the_download(self, tmp_path):
        def installer(app_dir, progress):
            progress(50, 100)
            progress(100, 100)

        def broken(done, total):
            raise RuntimeError("no widget")

        assert fs.ensure(str(tmp_path), lambda text: None, installer, on_progress=broken) is True
        assert fs.failed_attempts(str(tmp_path)) == 0

    def test_failure_says_why_and_never_raises(self, tmp_path):
        said = []

        def installer(app_dir, progress):
            raise su.UpdateError("download failed (HTTP 503)")

        assert fs.ensure(str(tmp_path), said.append, installer) is False
        assert said[-1] == "FFmpeg could not be installed automatically: download failed (HTTP 503)"

    def test_unexpected_error_is_caught_too(self, tmp_path):
        said = []

        def installer(app_dir, progress):
            raise RuntimeError("boom")

        assert fs.ensure(str(tmp_path), said.append, installer) is False
        assert "RuntimeError" in said[-1]

    def test_real_install_through_ensure(self, tmp_path):
        payload = good_archive()
        said = []
        with FakeGitHub() as gh:
            gh.routes[ASSET_PATH] = (200, {}, payload)

            def installer(app_dir, progress):
                return install_from(gh, Path(app_dir), payload, progress=progress)

            assert fs.ensure(str(tmp_path), said.append, installer) is True
        assert (tmp_path / "ffmpeg.exe").read_bytes() == FFMPEG_BYTES


class TestAttempts:
    """A download that arrives but cannot be installed must not repeat forever."""

    @staticmethod
    def arrives_then_fails(calls):
        def installer(app_dir, progress):
            calls.append(app_dir)
            progress(100, 100)
            raise su.UpdateError("ffmpeg.exe could not be written (PermissionError)")
        return installer

    def test_after_three_wasted_downloads_it_stops_downloading(self, tmp_path):
        calls, said = [], []
        for _ in range(fs.MAX_ATTEMPTS):
            assert fs.ensure(str(tmp_path), said.append, self.arrives_then_fails(calls)) is False
        assert len(calls) == fs.MAX_ATTEMPTS
        assert fs.failed_attempts(str(tmp_path)) == fs.MAX_ATTEMPTS

        said.clear()
        assert fs.ensure(str(tmp_path), said.append, self.arrives_then_fails(calls)) is False
        assert len(calls) == fs.MAX_ATTEMPTS  # no fourth download
        assert said == [f"FFmpeg not found. Installing it automatically failed {fs.MAX_ATTEMPTS} times; "
                        "please install it yourself."]

    def test_being_offline_is_tried_again_on_every_start(self, tmp_path):
        calls = []

        def offline(app_dir, progress):
            calls.append(app_dir)
            raise su.UpdateError("download failed (URLError)")

        for _ in range(fs.MAX_ATTEMPTS + 2):
            fs.ensure(str(tmp_path), lambda text: None, offline)
        assert len(calls) == fs.MAX_ATTEMPTS + 2
        assert fs.failed_attempts(str(tmp_path)) == 0

    def test_success_forgets_earlier_failures(self, tmp_path):
        fs.ensure(str(tmp_path), lambda text: None, self.arrives_then_fails([]))
        assert fs.failed_attempts(str(tmp_path)) == 1
        assert fs.ensure(str(tmp_path), lambda text: None, lambda app_dir, progress: "ok") is True
        assert fs.failed_attempts(str(tmp_path)) == 0
        assert not (tmp_path / "update" / fs.ATTEMPTS_NAME).exists()

    def test_a_newer_build_starts_counting_again(self, tmp_path, monkeypatch):
        for _ in range(fs.MAX_ATTEMPTS):
            fs.ensure(str(tmp_path), lambda text: None, self.arrives_then_fails([]))
        monkeypatch.setattr(fs, "FFMPEG_VERSION", "99.0")
        assert fs.failed_attempts(str(tmp_path)) == 0

    def test_unreadable_counter_counts_as_none(self, tmp_path):
        (tmp_path / "update").mkdir()
        (tmp_path / "update" / fs.ATTEMPTS_NAME).write_text("garbage", encoding="utf-8")
        assert fs.failed_attempts(str(tmp_path)) == 0


# -- gui.py: called on start --------------------------------------------------
# gui.py cannot be imported in tests (Tk, customtkinter); like
# tests/test_gui_contract.py these read its source. The helper itself is run
# for real, taken out of the source with the names it uses replaced by fakes.

def _gui_tree(source=None):
    return ast.parse(source if source is not None else GUI_PY.read_text(encoding="utf-8"))


def _start_check(source=None) -> ast.FunctionDef:
    for node in ast.walk(_gui_tree(source)):
        if isinstance(node, ast.FunctionDef) and node.name == "_run_ffmpeg_check_and_show_warning":
            return node
    raise AssertionError("gui.py has no _run_ffmpeg_check_and_show_warning()")


def _is_call_to(node, name) -> bool:
    return isinstance(node, ast.Call) and isinstance(node.func, ast.Name) and node.func.id == name


def start_check_installs_before_it_warns(source=None) -> bool:
    """`if _install_ffmpeg_on_windows(): return` stands before the dialog is scheduled."""
    check = _start_check(source)
    install_line = next(
        (node.lineno for node in ast.walk(check)
         if isinstance(node, ast.If) and _is_call_to(node.test, "_install_ffmpeg_on_windows")
         and any(isinstance(stmt, ast.Return) for stmt in node.body)),
        None,
    )
    warn_line = next(
        (node.lineno for node in ast.walk(check)
         if isinstance(node, ast.Assign) and isinstance(node.value, ast.Name)
         and node.value.id == "_show_ffmpeg_install_message"),
        None,
    )
    return install_line is not None and warn_line is not None and install_line < warn_line


def gui_nodes(*names):
    """Top-level functions and assignments of gui.py with these names, in file order."""
    found, seen = [], set()
    for node in _gui_tree().body:
        if isinstance(node, ast.FunctionDef):
            matching = {node.name} & set(names)
        elif isinstance(node, ast.Assign):
            matching = {t.id for t in node.targets if isinstance(t, ast.Name)} & set(names)
        else:
            continue
        if matching:
            found.append(node)
            seen |= matching
    assert seen == set(names), f"gui.py lacks {sorted(set(names) - seen)}"
    return found


class FakeBar:
    """The bottom bar: "indeterminate" (runs back and forth) while music downloads."""

    def __init__(self):
        self.values = []
        self.mode = "determinate"

    def winfo_exists(self):
        return True

    def cget(self, name):
        assert name == "mode"
        return self.mode

    def set(self, value):
        self.values.append(value)


BAR_STATE = ("_FFMPEG_DOWNLOAD_OVER", "_ffmpeg_download_fraction", "_ffmpeg_bar_shown", "_ffmpeg_bar_failed")


def load_bar(**state):
    namespace = {"progress_bar": FakeBar()}
    nodes = gui_nodes(*BAR_STATE, "_show_ffmpeg_download_progress")
    exec(compile(ast.Module(body=nodes, type_ignores=[]), str(GUI_PY), "exec"), namespace)
    namespace.update(state)
    return namespace


def load_helper(tmp_path, *, system, frozen, ensure_result, monkeypatch):
    nodes = gui_nodes(*BAR_STATE, "_install_ffmpeg_on_windows")
    calls = []

    def fake_ensure(app_dir, say, on_progress):
        calls.append(app_dir)
        say("hello from ensure")
        on_progress(30, 120)
        seen_while_downloading.append(namespace["_ffmpeg_download_fraction"])
        if ensure_result == "raise":
            raise RuntimeError("boom")
        return ensure_result

    seen_while_downloading = []

    monkeypatch.setattr(fs, "ensure", fake_ensure)
    monkeypatch.setenv("PATH", "C:\\Windows")
    # The core (utils/utils.py) is not in this repo; the helper resets its cache too.
    core = types.ModuleType("utils.utils")
    core._ffmpeg_cache = (False, None)
    package = types.ModuleType("utils")
    package.utils = core
    monkeypatch.setitem(sys.modules, "utils", package)
    monkeypatch.setitem(sys.modules, "utils.utils", core)
    namespace = {
        "platform": types.SimpleNamespace(system=lambda: system),
        "sys": types.SimpleNamespace(frozen=frozen) if frozen else types.SimpleNamespace(),
        "os": os,
        "get_script_directory": lambda: str(tmp_path),
        "output_queue": queue.Queue(),
        "_ffmpeg_cache": (False, None),
        "core": core,
        "seen_while_downloading": seen_while_downloading,
    }
    exec(compile(ast.Module(body=nodes, type_ignores=[]), str(GUI_PY), "exec"), namespace)
    return namespace, calls


class FakeApp:
    """Tk around app.mainloop(): before it runs, after() fails like the real one
    when called from another thread ("main thread is not in main loop")."""

    def __init__(self):
        self.loop_running = False
        self.calls_before_loop = 0
        self.scheduled = []

    def after(self, ms, func):
        if not self.loop_running:
            self.calls_before_loop += 1
            raise RuntimeError("main thread is not in main loop")
        self.scheduled.append(func)

    def run_scheduled(self):
        while self.scheduled:
            self.scheduled.pop(0)()


def load_start_check(*, found=False, installed=False):
    """The start check plus, if gui.py has them, the top-level names it hands the dialog through."""
    app = FakeApp()
    shown = []
    namespace = {
        "app": app,
        "current_settings": {},
        "locate_ffmpeg": lambda configured, extra_search_dirs: "ffmpeg.exe" if found else None,
        "_ffmpeg_search_directories": lambda: [],
        "_install_ffmpeg_on_windows": lambda: installed,
        "_show_ffmpeg_install_message": lambda: shown.append("dialog"),
    }
    handover = [n for n in _gui_tree().body
                if (isinstance(n, ast.FunctionDef) and n.name == "_open_pending_ffmpeg_warning")
                or (isinstance(n, ast.Assign) and any(
                    isinstance(t, ast.Name) and t.id == "_ffmpeg_warning_pending" for t in n.targets))]
    nodes = handover + [_start_check()]
    exec(compile(ast.Module(body=nodes, type_ignores=[]), str(GUI_PY), "exec"), namespace)
    return namespace, app, shown


def start_then_poll(namespace, app, polls=1):
    """The check runs in its thread before the main loop; then update_log_area polls."""
    namespace["_run_ffmpeg_check_and_show_warning"]()
    app.loop_running = True
    hand_over = namespace.get("_open_pending_ffmpeg_warning", lambda app: None)
    for _ in range(polls):
        hand_over(app)
        app.run_scheduled()


class TestWarningDialog:
    """A quick failure (offline, folder read-only) ends the check before the main loop runs."""

    def test_dialog_shows_when_the_check_fails_before_the_main_loop(self):
        namespace, app, shown = load_start_check()
        start_then_poll(namespace, app)
        assert shown == ["dialog"]

    def test_the_check_thread_never_touches_tk(self):
        namespace, app, _ = load_start_check()
        namespace["_run_ffmpeg_check_and_show_warning"]()
        assert app.calls_before_loop == 0 and app.scheduled == []

    def test_dialog_shows_when_the_check_ends_late(self):
        """Download attempt ran into a timeout: the log polling ran long before the check ended."""
        namespace, app, shown = load_start_check()
        app.loop_running = True
        hand_over = namespace.get("_open_pending_ffmpeg_warning", lambda app: None)
        hand_over(app)
        app.run_scheduled()
        assert shown == []
        namespace["_run_ffmpeg_check_and_show_warning"]()
        hand_over(app)
        app.run_scheduled()
        assert shown == ["dialog"]

    def test_dialog_shows_only_once(self):
        namespace, app, shown = load_start_check()
        start_then_poll(namespace, app, polls=3)
        assert shown == ["dialog"]

    @pytest.mark.parametrize("found, installed", [(True, False), (False, True)])
    def test_no_dialog_when_ffmpeg_is_there(self, found, installed):
        namespace, app, shown = load_start_check(found=found, installed=installed)
        start_then_poll(namespace, app)
        assert shown == []

    def test_log_polling_hands_the_dialog_over(self):
        poll = next(n for n in _gui_tree().body
                    if isinstance(n, ast.FunctionDef) and n.name == "update_log_area")
        assert any(_is_call_to(n, "_open_pending_ffmpeg_warning") for n in ast.walk(poll))

    def test_no_silent_bare_except_in_the_check(self):
        handlers = [n for n in ast.walk(_start_check()) if isinstance(n, ast.ExceptHandler)]
        assert all(h.type is not None for h in handlers)


class TestGuiWiring:
    def test_start_check_tries_the_install_before_the_warning(self):
        assert start_check_installs_before_it_warns()

    def test_the_wiring_check_notices_a_removed_call(self):
        source = GUI_PY.read_text(encoding="utf-8").replace(
            "if _install_ffmpeg_on_windows():", "if False:")
        assert not start_check_installs_before_it_warns(source)

    def test_the_wiring_check_notices_a_dialog_despite_success(self):
        source = GUI_PY.read_text(encoding="utf-8")
        marker = "                    if _install_ffmpeg_on_windows():\n                        return\n"
        assert marker in source
        no_return = source.replace(marker, marker.replace("return", "pass"))
        assert not start_check_installs_before_it_warns(no_return)

    def test_a_hidden_warning_does_not_stop_the_install(self):
        """"Don't show this message again" hides the dialog, never the download:
        people without ffmpeg are the ones who ticked it."""
        tree = _gui_tree()
        helper = next(n for n in tree.body
                      if isinstance(n, ast.FunctionDef) and n.name == "_install_ffmpeg_on_windows")
        for func in (_start_check(), helper):
            strings = [n.value for n in ast.walk(func)
                       if isinstance(n, ast.Constant) and isinstance(n.value, str)]
            assert "hide_ffmpeg_warning" not in strings

    def test_installed_ffmpeg_is_found_from_then_on(self, tmp_path, monkeypatch):
        namespace, calls = load_helper(tmp_path, system="Windows", frozen=True,
                                       ensure_result=True, monkeypatch=monkeypatch)
        assert namespace["_install_ffmpeg_on_windows"]() is True
        assert calls == [str(tmp_path)]
        # the "not found" from the start is forgotten, in gui.py and in the core
        assert namespace["_ffmpeg_cache"] is None
        assert namespace["core"]._ffmpeg_cache is None
        assert os.environ["PATH"].split(os.pathsep)[0] == str(tmp_path)
        assert namespace["output_queue"].get_nowait() == "|GRAY|hello from ensure|RESET|\n"
        assert namespace["seen_while_downloading"] == [0.25]
        assert namespace["_ffmpeg_download_fraction"] == namespace["_FFMPEG_DOWNLOAD_OVER"]

    def test_failed_install_falls_back_to_the_instructions(self, tmp_path, monkeypatch):
        namespace, _ = load_helper(tmp_path, system="Windows", frozen=True,
                                   ensure_result=False, monkeypatch=monkeypatch)
        assert namespace["_install_ffmpeg_on_windows"]() is False
        assert namespace["_ffmpeg_cache"] == (False, None)
        assert namespace["core"]._ffmpeg_cache == (False, None)
        assert os.environ["PATH"] == "C:\\Windows"
        # the bar must not stay where the failed download stopped
        assert namespace["_ffmpeg_download_fraction"] == namespace["_FFMPEG_DOWNLOAD_OVER"]

    def test_the_bar_is_released_even_if_the_install_blows_up(self, tmp_path, monkeypatch):
        namespace, _ = load_helper(tmp_path, system="Windows", frozen=True,
                                   ensure_result="raise", monkeypatch=monkeypatch)
        with pytest.raises(RuntimeError):
            namespace["_install_ffmpeg_on_windows"]()
        assert namespace["_ffmpeg_download_fraction"] == namespace["_FFMPEG_DOWNLOAD_OVER"]

    @pytest.mark.parametrize("system, frozen", [("Darwin", True), ("Linux", True), ("Windows", False)])
    def test_only_the_frozen_windows_app_downloads(self, tmp_path, monkeypatch, system, frozen):
        namespace, calls = load_helper(tmp_path, system=system, frozen=frozen,
                                       ensure_result=True, monkeypatch=monkeypatch)
        assert namespace["_install_ffmpeg_on_windows"]() is False
        assert calls == []
        assert namespace["_ffmpeg_download_fraction"] is None  # the bar is never touched


class TestProgressBar:
    """The bottom progress bar of the main window follows the FFmpeg download."""

    def test_no_ffmpeg_download_leaves_the_bar_alone(self):
        namespace = load_bar()
        namespace["_show_ffmpeg_download_progress"]()
        assert namespace["progress_bar"].values == []

    def test_the_bar_follows_the_download(self):
        namespace = load_bar()
        for fraction in (0.0, 0.4, 1.0):
            namespace["_ffmpeg_download_fraction"] = fraction
            namespace["_show_ffmpeg_download_progress"]()
        assert namespace["progress_bar"].values == [0.0, 0.4, 1.0]

    def test_the_bar_goes_back_to_empty_once(self):
        namespace = load_bar()
        namespace["_ffmpeg_download_fraction"] = namespace["_FFMPEG_DOWNLOAD_OVER"]
        namespace["_show_ffmpeg_download_progress"]()
        namespace["_show_ffmpeg_download_progress"]()
        assert namespace["progress_bar"].values == [0]
        assert namespace["_ffmpeg_download_fraction"] is None

    def test_a_running_music_download_keeps_the_bar(self):
        namespace = load_bar()
        bar = namespace["progress_bar"]
        bar.mode = "indeterminate"
        namespace["_ffmpeg_download_fraction"] = 0.4
        namespace["_show_ffmpeg_download_progress"]()
        assert bar.values == []
        # ... and FFmpeg gets it back when the music download ends
        bar.mode = "determinate"
        namespace["_show_ffmpeg_download_progress"]()
        assert bar.values == [0.4]

    def test_the_pause_between_queued_downloads_is_still_a_music_download(self):
        """gui.py clears download_process_active between queue items but the
        bar keeps running; a value set then would not be visible."""
        namespace = load_bar(download_process_active=False)
        namespace["progress_bar"].mode = "indeterminate"
        namespace["_ffmpeg_download_fraction"] = 0.4
        namespace["_show_ffmpeg_download_progress"]()
        assert namespace["progress_bar"].values == []

    def test_ffmpeg_ending_during_a_music_download_does_not_reset_its_bar(self):
        namespace = load_bar()
        namespace["progress_bar"].mode = "indeterminate"
        namespace["_ffmpeg_download_fraction"] = namespace["_FFMPEG_DOWNLOAD_OVER"]
        namespace["_show_ffmpeg_download_progress"]()
        assert namespace["progress_bar"].values == []
        assert namespace["_ffmpeg_download_fraction"] is None

    def test_an_unchanged_value_is_not_drawn_again(self):
        namespace = load_bar()
        namespace["_ffmpeg_download_fraction"] = 0.4
        for _ in range(5):
            namespace["_show_ffmpeg_download_progress"]()
        assert namespace["progress_bar"].values == [0.4]

    def test_after_a_music_download_the_same_value_is_drawn_again(self):
        """The music download empties the bar when it ends."""
        namespace = load_bar()
        bar = namespace["progress_bar"]
        namespace["_ffmpeg_download_fraction"] = 0.4
        namespace["_show_ffmpeg_download_progress"]()
        bar.mode = "indeterminate"
        namespace["_show_ffmpeg_download_progress"]()
        bar.mode = "determinate"
        namespace["_show_ffmpeg_download_progress"]()
        assert bar.values == [0.4, 0.4]

    def test_a_bar_that_failed_once_is_left_alone(self):
        namespace = load_bar(_ffmpeg_bar_failed=True)
        namespace["_ffmpeg_download_fraction"] = 0.4
        namespace["_show_ffmpeg_download_progress"]()
        assert namespace["progress_bar"].values == []

    def test_the_log_loop_gives_up_on_a_failing_bar(self):
        """Otherwise the same error is printed on every tick of the download."""
        loop = gui_nodes("update_log_area")[0]
        handlers = [h for h in ast.walk(loop) if isinstance(h, ast.ExceptHandler)]
        assert any(
            isinstance(node, ast.Constant) and node.value == "_ffmpeg_bar_failed"
            for handler in handlers for node in ast.walk(handler)
        )

    def test_a_window_that_is_not_built_yet_is_no_error(self):
        namespace = load_bar()
        del namespace["progress_bar"]
        namespace["_ffmpeg_download_fraction"] = 0.4
        namespace["_show_ffmpeg_download_progress"]()  # must not raise

    def test_the_log_loop_updates_the_bar(self):
        loop = gui_nodes("update_log_area")[0]
        assert any(_is_call_to(node, "_show_ffmpeg_download_progress") for node in ast.walk(loop))
