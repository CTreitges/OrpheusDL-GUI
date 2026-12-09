"""The real reason of a failed track reaches the failed list and error.txt.

With concurrent downloads > 1 the core runs ``download_track(verbose=False)``:
its message ``Download failed: <reason>`` is printed into a no-op and
``return_with_blank_line(None)`` logs only ``Download failed`` (core
orpheus/music_downloader.py at ORPHEUS_REF d8f339e, download_track lines
4904-4916 and 4938-4950). FakeCoreDownloader below copies exactly that shape:
the failure is logged from inside the ``except`` block of a method named
``download_track``. hires.failure_reason must turn that into the exception text,
for error.txt and for the failed-tracks list of gui.py.
"""

from __future__ import annotations

import ast
import sys
import threading
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from hires import failure_reason as fr  # noqa: E402

REPO = Path(__file__).resolve().parents[1]
GUI_PY = REPO / "gui.py"


def simplify(text: str) -> str:
    """Stand-in for the core's simplify_error_message: first line, trimmed."""
    return text.strip().splitlines()[0]


def make_core_class():
    class FakeCoreDownloader:
        """Shape of the core: log from return_with_blank_line inside except."""

        def __init__(self):
            self.error_log = []  # what the core writes into error.txt

        def _log_track_download_error(self, reason, track_id=None, **kwargs):
            self.error_log.append((track_id, reason))

        def download_track(self, track_id, fail_with=None, verbose=True):
            def return_with_blank_line(value, failure_reason=None):
                if value is None:
                    self._log_track_download_error(
                        reason=failure_reason or "Download failed", track_id=track_id
                    )
                return value

            if fail_with == "no-info":
                # Failure without an exception (core: "No download info available").
                return return_with_blank_line(None)
            try:
                if fail_with:
                    raise RuntimeError(fail_with)
            except Exception:
                return return_with_blank_line(None)
            return f"/music/{track_id}.flac"

    return FakeCoreDownloader


@pytest.fixture
def core():
    cls = make_core_class()
    fr.install(cls, simplify=simplify)
    return cls()


def run_like_gui_worker(downloader, track_id, fail_with):
    """What gui.py's concurrent download_worker does with the result."""
    fr.reset()
    result = downloader.download_track(track_id, fail_with=fail_with, verbose=False)
    if result is None:
        return fr.failed_track_error()
    return None


class TestErrorTxtReason:
    def test_exception_text_replaces_download_failed(self, core):
        core.download_track("t1", fail_with="ffmpeg failed\nexit status 1", verbose=False)
        assert core.error_log == [("t1", "ffmpeg failed")]

    def test_specific_reason_of_the_core_stays(self, core):
        try:
            raise RuntimeError("must not replace a specific reason")
        except RuntimeError:
            core._log_track_download_error(reason="Not available (region-locked)", track_id="t2")
        assert core.error_log == [("t2", "Not available (region-locked)")]

    def test_failure_without_exception_stays_generic(self, core):
        core.download_track("t3", fail_with="no-info", verbose=False)
        assert core.error_log == [("t3", "Download failed")]

    def test_unrelated_outer_exception_is_not_taken(self, core):
        try:
            raise ValueError("outer retry handler")
        except ValueError:
            core.download_track("t4", fail_with="no-info", verbose=False)
        assert core.error_log == [("t4", "Download failed")]

    def test_install_twice_wraps_once(self):
        cls = make_core_class()
        fr.install(cls, simplify=simplify)
        fr.install(cls, simplify=simplify)
        d = cls()
        d.download_track("t5", fail_with="ffmpeg failed", verbose=False)
        assert d.error_log == [("t5", "ffmpeg failed")]


class TestFailedListReason:
    def test_worker_error_carries_the_reason(self, core):
        err = run_like_gui_worker(core, "t1", "ffmpeg failed")
        assert str(err) == "ffmpeg failed"

    def test_worker_error_without_reason_says_download_failed(self, core):
        err = run_like_gui_worker(core, "t2", "no-info")
        assert str(err) == "Download failed"

    def test_reason_of_a_previous_track_does_not_leak(self, core):
        run_like_gui_worker(core, "t1", "ffmpeg failed")
        err = run_like_gui_worker(core, "t2", "no-info")
        assert str(err) == "Download failed"

    def test_parallel_tracks_keep_their_own_reason(self, core):
        reasons = [f"reason {i}" for i in range(12)]
        barrier = threading.Barrier(4)

        def job(i):
            fr.reset()
            barrier.wait(timeout=5)  # all four threads inside the same phase
            core.download_track(f"t{i}", fail_with=reasons[i], verbose=False)
            barrier.wait(timeout=5)
            return i, str(fr.failed_track_error())

        with ThreadPoolExecutor(max_workers=4) as pool:
            got = dict(pool.map(job, range(4)))
        assert got == {i: reasons[i] for i in range(4)}
        assert sorted(core.error_log) == sorted((f"t{i}", reasons[i]) for i in range(4))

    def test_multi_line_reason_of_the_core_stays_one_list_line(self, core):
        """Review PR #13: track_info.error with a newline must not split the list line."""
        fr.reset()
        core._log_track_download_error(reason="Track unavailable\nregion locked in DE", track_id="t1")
        assert core.error_log == [("t1", "Track unavailable\nregion locked in DE")]
        assert str(fr.failed_track_error()) == "Track unavailable region locked in DE"

    def test_failing_simplify_still_writes_the_error_log(self):
        """Review PR #13: an error while finding the reason must not stop error.txt."""
        cls = make_core_class()

        def broken_simplify(_text):
            raise ValueError("simplify broke")

        fr.install(cls, simplify=broken_simplify)
        d = cls()
        err = run_like_gui_worker(d, "t1", "ffmpeg failed")
        assert d.error_log == [("t1", "Download failed")]
        assert str(err) == "Download failed"

    def test_list_line_matches_the_failed_panel_parser(self, core):
        """gui.py prints '01/02 ❌ <name>: <reason> (failed)'; the panel regex reads the reason."""
        import re

        err = run_like_gui_worker(core, "t1", "ffmpeg failed: code 1")
        line = f"01/02 ❌ Artist - Song: {err} |GRAY|(failed)|RESET|"
        plain = re.sub(r"\|(?:RED|YELLOW|GRAY|GREEN|WHITE|RESET|PLATFORM_\w+)\|", "", line).strip()
        m = re.search(r"\d+/\d+\s+(?:❌|x)\s+(.+?)(?::\s+(.+?))?\s*\(failed\)\s*$", plain)
        assert m and m.group(2) == "ffmpeg failed: code 1"


@pytest.fixture(scope="module")
def worker_source():
    """download_worker(index, args) of the patched _concurrent_download_tracks."""
    src = GUI_PY.read_text(encoding="utf-8")
    for node in ast.walk(ast.parse(src)):
        if (
            isinstance(node, ast.FunctionDef)
            and node.name == "download_worker"
            and [a.arg for a in node.args.args] == ["index", "args"]
        ):
            return ast.get_source_segment(src, node)
    pytest.fail("download_worker(index, args) not found in gui.py")


class TestGuiWiring:
    """gui.py really uses the module (gui.py imports tkinter, so read its source)."""

    def test_worker_no_longer_puts_the_fixed_text(self, worker_source):
        assert 'Exception("Download failed")' not in worker_source

    def test_worker_resets_and_reads_the_reason(self, worker_source):
        assert "failure_reason.reset()" in worker_source
        assert "failure_reason.failed_track_error()" in worker_source

    def test_patch_is_installed_on_the_core_downloader(self):
        calls = [
            node
            for node in ast.walk(ast.parse(GUI_PY.read_text(encoding="utf-8")))
            if isinstance(node, ast.Call)
            and isinstance(node.func, ast.Attribute)
            and node.func.attr == "install"
            and isinstance(node.func.value, ast.Name)
            and node.func.value.id == "failure_reason"
            and node.args
            and isinstance(node.args[0], ast.Name)
            and node.args[0].id == "Downloader"
        ]
        assert len(calls) == 1
