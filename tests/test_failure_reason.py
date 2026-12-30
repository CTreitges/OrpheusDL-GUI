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
import functools
import queue
import re
import sys
import threading
import time
import types
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import pytest
import real_app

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

    def test_multi_line_reason_of_the_core_stays_one_list_line(self):
        """Review PR #13: track_info.error with a newline must not split the list line."""
        cls = make_core_class()
        fr.install(cls)
        core = cls()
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


# --- gui.py for real: its patch around a core shaped like the current one, and its log reader ---

UNAVAILABLE = "This song is unavailable."
NOT_AVAILABLE = "Not available (unstreamable, removed, or region-locked)"

GUI_FUNCTIONS = {
    "_clear_failed_tracks",
    "_add_failed_track",
    "_note_single_track",
    "_detect_failed_track_from_log",
    "update_log_area",
    "patch_download_file_for_cancellation",
}
GUI_VARIABLES = {
    "_failed_tracks_session",
    "_current_download_track_name",
    "_failed_track_waits_for_reason",
    "_concurrent_failed_names",
}


@functools.lru_cache(maxsize=1)
def _gui_code():
    """The functions and variables of the failed list, compiled once (gui.py has 23,000 lines)."""
    body = [
        node
        for node in ast.parse(GUI_PY.read_text(encoding="utf-8")).body
        if (isinstance(node, ast.FunctionDef) and node.name in GUI_FUNCTIONS)
        or (isinstance(node, ast.Assign) and getattr(node.targets[0], "id", "") in GUI_VARIABLES)
    ]
    return compile(ast.Module(body=body, type_ignores=[]), str(GUI_PY), "exec")


class FakeService:
    def __init__(self, names):
        self.names = names

    def get_track_info(self, track_id, _quality, _codecs, **_kwargs):
        if isinstance(self.names[track_id], Exception):
            raise self.names[track_id]
        return types.SimpleNamespace(name=self.names[track_id], artists=[])


def _fake_core_modules(monkeypatch, outcomes, names):
    """``outcomes[track_id]``: (value download_track returns, reason, how far it gets).

    How far: True = title line printed, False = refused after the track info came ("not streamable"),
    None = not even the track info came (login, network, rate limit).
    """

    class Downloader:
        def __init__(self):
            self.service = FakeService(names)
            self.global_settings = {
                "general": {"download_quality": "hifi"},
                "codecs": {"spatial_codecs": False, "proprietary_codecs": False},
            }
            self.oprinter = Oprinter()
            self.error_log = []
            self.lines = queue.Queue()  # replaced by the GUI's queue

        def print(self, message, drop_level=0):
            self.lines.put(f"{message}\n")

        def _log_track_download_error(self, reason, track_id=None, track_info=None, **kwargs):
            self.error_log.append((track_id, reason))

        def download_track(self, track_id, verbose=True):
            if isinstance(outcomes[track_id], Exception):
                raise outcomes[track_id]
            value, reason, header = outcomes[track_id]
            show = self.print if verbose else (lambda *a, **k: None)
            if header:
                show(f"=== Downloading track {names[track_id]} ({track_id}) ===")
            if value is None or value in (UNAVAILABLE, "RATE_LIMITED"):
                show("=== ❌ Track failed ===")
                if value != "RATE_LIMITED":
                    info = None if header is None else types.SimpleNamespace(name=names[track_id])
                    self._log_track_download_error(reason=reason, track_id=track_id, track_info=info)
            else:
                show("=== ✅ Track completed ===")
            return value

        def _concurrent_download_tracks(self, *args, **kwargs):
            raise AssertionError("gui.py replaces this method")

    class Oprinter:
        printed = []

        def oprint(self, message, drop_level=0):
            type(self).printed.append(message)

    models = types.ModuleType("utils.models")
    models.Oprinter = Oprinter
    models.QualityEnum = {"HIFI": 1}
    models.CodecOptions = lambda **kwargs: kwargs
    throttle = types.ModuleType("utils.tidal_throttle")
    throttle.resolve_tidal_throttle = lambda *a: None
    throttle.TidalInterTrackGateSync = throttle.RequestsPerMinuteLimiterSync = None
    utils_utils = types.ModuleType("utils.utils")
    utils_utils.download_file = lambda *a, **k: None
    utils_package = types.ModuleType("utils")
    utils_package.utils = utils_utils
    core = types.ModuleType("orpheus.music_downloader")
    core.Downloader = Downloader
    core.simplify_error_message = simplify
    orpheus_package = types.ModuleType("orpheus")
    orpheus_package.music_downloader = core
    for module in (models, throttle, utils_utils, utils_package, core, orpheus_package):
        monkeypatch.setitem(sys.modules, module.__name__, module)
    return Downloader


class Gui:
    """The failed list of gui.py: a download fills the queue, update_log_area reads it."""

    def __init__(self, monkeypatch, outcomes, names):
        downloader_cls = _fake_core_modules(monkeypatch, outcomes, names)
        self.ns = {
            "re": re,
            "queue": queue,
            "time": time,
            "output_queue": queue.Queue(),
            "_download_cancelled": False,
            "_pause_countdown_line_start": None,
            "_refresh_failed_panel": lambda: None,
            "_show_ffmpeg_download_progress": lambda: None,
            "_open_pending_ffmpeg_warning": lambda app: None,
            "_open_pending_init_ui": lambda app: None,
            "_maybe_auto_open_qobuz_auth_url": lambda msg: None,
            "log_to_textbox": lambda text, error=False: self.log.append(text),
            "app": None,
        }
        self.log = []
        exec(_gui_code(), self.ns)
        self.ns["patch_download_file_for_cancellation"]()
        self.downloader = downloader_cls()
        self.downloader.lines = self.ns["output_queue"]

    def concurrent(self, track_ids):
        args = [{"track_id": track_id} for track_id in track_ids]
        return self.downloader._concurrent_download_tracks(track_ids, args, 2)

    def failed_list(self):
        while not self.ns["output_queue"].empty():
            self.ns["update_log_area"]()
        return self.ns["_failed_tracks_session"]


OK = ("/music/ok.flac", None, True)


class TestUnavailableTrack:
    def test_counts_as_failed_with_concurrent_downloads(self, monkeypatch):
        gui = Gui(
            monkeypatch,
            {"1": OK, "2": (UNAVAILABLE, NOT_AVAILABLE, True)},
            {"1": "Here", "2": "Gone"},
        )
        results = sorted(gui.concurrent(["1", "2"]), key=lambda r: r[0])

        assert results[0] == (0, "/music/ok.flac", None)
        assert results[1][:2] == (1, None)
        assert str(results[1][2]) == NOT_AVAILABLE
        assert gui.failed_list() == [("Gone", NOT_AVAILABLE)]
        assert not any("✓ Gone" in line for line in gui.log)
        assert gui.downloader.oprinter.printed[-1] == "2 tracks processed! (1 downloaded, 1 failed)"


class TestTitleWithColon:
    @pytest.mark.parametrize(
        "title, reason",
        [
            ("Mission: Impossible", "ffmpeg failed"),
            ("Mission: Impossible", "ffmpeg failed: code 1"),
            ("Act 1: Scene 2: Finale", "Network/connection error"),
            ("Plain title", "ffmpeg failed: code 1"),
        ],
    )
    def test_title_and_reason_stay_apart(self, monkeypatch, title, reason):
        gui = Gui(monkeypatch, {"1": (None, reason, True)}, {"1": title})
        gui.concurrent(["1"])
        assert gui.failed_list() == [(title, reason)]

    def test_line_of_an_unknown_name_is_split_at_the_first_colon(self):
        assert fr.split_failed_entry("Song: code: 1", set()) == ("Song", "code: 1")
        assert fr.split_failed_entry("Song", set()) == ("Song", "")
        assert fr.split_failed_entry("Song:", set()) == ("Song", "")
        assert fr.split_failed_entry("A: B:", {"A: B"}) == ("A: B", "")

    def test_names_are_forgotten_with_the_list(self, monkeypatch):
        gui = Gui(monkeypatch, {"1": (None, "ffmpeg failed", True)}, {"1": "A: B"})
        gui.concurrent(["1"])
        assert gui.failed_list()
        gui.ns["_clear_failed_tracks"]()
        assert gui.failed_list() == []
        assert not gui.ns["_concurrent_failed_names"]


class TestSingleTrackReason:
    @pytest.mark.parametrize(
        "outcome, reason",
        [
            ((None, "ffmpeg failed: code 1", True), "ffmpeg failed: code 1"),
            ((UNAVAILABLE, NOT_AVAILABLE, True), NOT_AVAILABLE),
            (("RATE_LIMITED", None, True), "Rate limited"),
        ],
    )
    def test_failed_list_names_the_reason(self, monkeypatch, outcome, reason):
        gui = Gui(monkeypatch, {"1": outcome}, {"1": "Song"})
        assert gui.downloader.download_track("1") == outcome[0]
        assert gui.failed_list() == [("Song", reason)]
        assert not any(isinstance(line, tuple) for line in gui.log)

    def test_track_that_fails_before_its_header_gets_its_own_name(self, monkeypatch):
        """The core refuses it before "=== Downloading track": the last name seen is the track before it."""
        gui = Gui(
            monkeypatch,
            {"1": OK, "2": (None, "is not streamable", False)},
            {"1": "Good song", "2": "Refused song"},
        )
        gui.downloader.download_track("1")
        gui.downloader.download_track("2")
        assert gui.failed_list() == [("Refused song", "is not streamable")]

    @pytest.mark.parametrize(
        "outcome, reason",
        [((None, "HTTP Error 500", None), "HTTP Error 500"), (("RATE_LIMITED", None, None), "Rate limited")],
    )
    def test_track_without_any_info_is_not_listed_as_the_track_before(self, monkeypatch, outcome, reason):
        """Review PR #23: the finished track before it got the reason of the failed one."""
        gui = Gui(monkeypatch, {"1": OK, "42": outcome}, {"1": "Good song", "42": "never known"})
        gui.downloader.download_track("1")
        gui.downloader.download_track("42")
        assert gui.failed_list() == [("Track 42", reason)]

    def test_list_says_what_error_txt_says(self, monkeypatch):
        """Review PR #23: the raw exception text can hold an address with a token."""
        raw = "Network error\nurl: /gateway?api_token=secret-0815"
        gui = Gui(monkeypatch, {"1": (None, raw, True)}, {"1": "Song"})
        gui.downloader.download_track("1")
        gui.concurrent(["1"])
        assert gui.failed_list() == [("Song", "Network error")] * 2

    def test_title_and_reason_stay_one_short_line(self, monkeypatch):
        gui = Gui(monkeypatch, {"1": (None, "x" * 5000, True)}, {"1": "Two\nlines"})
        gui.downloader.download_track("1")
        [(name, reason)] = gui.failed_list()
        assert name == "Two lines"
        assert len(reason) == fr.MAX_LISTED and reason.endswith("...")

    @pytest.mark.parametrize(
        "track_id, name",
        [
            ("42", "Track 42"),
            ({"id": 42}, "Track 42"),
            (types.SimpleNamespace(id="42"), "Track 42"),
            ("{'id': '42', 'title': 'x'}", "Unknown track"),
            ("%7B%27id%27%3A%2042%7D", "Unknown track"),
            (None, "Unknown track"),
        ],
    )
    def test_name_until_the_title_is_known(self, track_id, name):
        assert fr.track_start(track_id).name == name

    def test_every_track_keeps_its_own_reason(self, monkeypatch):
        gui = Gui(
            monkeypatch,
            {"1": (None, "reason 1", True), "2": OK, "3": (None, "reason 3", True)},
            {"1": "One", "2": "Two", "3": "Three"},
        )
        for track_id in ("1", "2", "3"):
            gui.downloader.download_track(track_id)
        assert gui.failed_list() == [("One", "reason 1"), ("Three", "reason 3")]

    def test_finished_track_puts_nothing_into_the_list(self, monkeypatch):
        gui = Gui(monkeypatch, {"1": OK}, {"1": "Song"})
        gui.downloader.download_track("1")
        assert gui.failed_list() == []

    def test_reason_without_a_banner_changes_no_entry(self, monkeypatch):
        gui = Gui(monkeypatch, {}, {})
        gui.ns["_add_failed_track"]("Concurrent", "its own reason")
        gui.ns["output_queue"].put(fr.TrackFailure("Other", "other reason"))
        assert gui.failed_list() == [("Concurrent", "its own reason")]


class TestRawErrorOfTheWorker:
    """With concurrent downloads the worker asks for the track info itself; its errors reach list and log directly."""

    RAW = "Bad gateway for https://api.example/x?api_token=secret-0815 (try later)"

    @pytest.mark.parametrize("fails_in", ["get_track_info", "download_track"])
    def test_no_code_in_list_or_log(self, monkeypatch, fails_in):
        error = RuntimeError(self.RAW)
        gui = Gui(monkeypatch, {"1": error}, {"1": error if fails_in == "get_track_info" else "Song"})
        gui.concurrent(["1"])
        [(name, reason)] = gui.failed_list()
        assert name == ("Track 1" if fails_in == "get_track_info" else "Song")
        assert reason == "Bad gateway for https://api.example/x?… (try later)"
        assert "secret-0815" not in "".join(gui.log)

    def test_a_huge_error_text_becomes_one_short_line(self, monkeypatch):
        """Review PR #24: 320 KB in one line stopped the window for 0.7 seconds."""
        gui = Gui(monkeypatch, {}, {"1": RuntimeError("{" + "x" * 320_000 + "}")})
        gui.concurrent(["1"])
        [(_name, reason)] = gui.failed_list()
        assert len(reason) == fr.MAX_LISTED and max(map(len, gui.log)) < 2 * fr.MAX_LISTED

    def test_a_hint_how_to_sign_in_stays_readable(self, monkeypatch):
        """The core's simplify_error_message would make "Authentication error" of it."""
        hint = "Qobuz credentials are missing.\nSign in under Settings, see https://help.example/?code=secret-0815"
        gui = Gui(monkeypatch, {}, {"1": RuntimeError(hint)})
        gui.concurrent(["1"])
        assert gui.failed_list() == [
            ("Track 1", "Qobuz credentials are missing. Sign in under Settings, see https://help.example/?…")]

    def test_a_short_outage_does_not_look_like_a_missing_track(self, monkeypatch):
        """The core's simplify_error_message makes "Not available (404)" of every "unavailable"."""
        error = "503 Server Error: Service Unavailable for url: https://api.example/x?sig=secret-0815"
        monkeypatch.setitem(globals(), "simplify", lambda text: "Not available (404)")
        gui = Gui(monkeypatch, {}, {"1": RuntimeError(error)})
        gui.concurrent(["1"])
        assert gui.failed_list() == [("Track 1", "503 Server Error: Service Unavailable for url: https://api.example/x?…")]

    def test_an_error_text_is_never_taken_for_a_status(self, monkeypatch):
        gui = Gui(monkeypatch, {}, {"1": RuntimeError("SKIPPED")})
        gui.concurrent(["1"])
        assert gui.failed_list() == [("Track 1", "SKIPPED")]


class TestHideCodes:
    @pytest.mark.parametrize("text, shown", [
        ("Max retries exceeded with url: /x?api_token=s3cret&v=1 (Caused by X)", "Max retries exceeded with url: /x?… (Caused by X)"),
        ("see https://h.example/cb#access_token=s3cret", "see https://h.example/cb?…"),
        ("https://h.example/a?b?sig=s3cret", "https://h.example/a?b?…"),
        ('{"message": "see https://h.example/a?sig=s3cret"}', '{"message": "see https://h.example/a?…"}'),
        ("https://h.example/a?q=Don't&sig=s3cret", "https://h.example/a?…"),
        (r'{"message": "bad \"https://h.example/a?sig=s3cret\" here"}', r'{"message": "bad \"https://h.example/a?…\" here"}'),
        (r"https://h.example/a?b=1\u0026sig=s3cret", "https://h.example/a?…"),
        ("What now? a = b", "What now? a = b"),
        ("https://h.example/song/1", "https://h.example/song/1"),
    ])
    def test_only_what_follows_the_address_is_hidden(self, text, shown):
        assert fr.hide_codes(text) == shown

    def test_a_long_text_takes_no_time(self):
        started = time.perf_counter()
        fr.hide_codes("?" * 300_000 + "a" * 300_000)
        assert time.perf_counter() - started < 1

    def test_the_reason_of_download_track_is_cleaned_too(self, core):
        """The core's simplifier lets some addresses through (review PR #24, V5)."""
        err = run_like_gui_worker(core, "t1", "foo: https://h.example/f?sig=s3cret")
        assert str(err) == "foo: https://h.example/f?…"
        assert core.error_log == [("t1", "foo: https://h.example/f?…")], "error.txt stays in the music folder"

    def test_codes_are_hidden_before_the_core_shortens_the_text(self):
        """It may keep only what follows the last colon: "30&sig=s3cret", no "?" left to see."""
        cls = make_core_class()
        fr.install(cls, simplify=lambda text: text.split(":")[-1].strip())
        downloader = cls()
        err = run_like_gui_worker(downloader, "t1", "Bad gateway for https://h.example/f?exp=12:30&sig=s3cret")
        assert "s3cret" not in str(err) and "s3cret" not in str(downloader.error_log)

    def test_the_simplifier_of_the_core_never_gets_a_huge_text(self):
        """Its search for JSON is quadratic: 320 KB of brackets would stop the window for some 40 seconds."""
        seen = []
        cls = make_core_class()
        fr.install(cls, simplify=lambda text: seen.append(len(text)) or text)
        run_like_gui_worker(cls(), "t1", "}" + "{" * 320_000)
        assert seen and max(seen) <= fr.MAX_TEXT

    @pytest.mark.parametrize("line, hidden", [
        ("Could not get track info for 5: qobuz --> /x?api_token=s3cret", True),
        ("Track unavailable: /x?api_token=s3cret", True),
        ("Download failed with exception: Max retries exceeded with url: /x?api_token=s3cret", True),
        ("Download failed: Bad gateway for /x?api_token=s3cret", True),
        ("Album download failed: Bad gateway for /x?api_token=s3cret", True),
        ("Failed to retrieve label info for ID 5: Bad gateway for /x?api_token=s3cret", True),
        ("       Original error: /x?api_token=s3cret", True),
        ("Waiting for browser login... (Link: https://www.qobuz.com/signin/oauth?ext_app_id=1&redirect_url=http://localhost:1)", False),
    ])
    def test_the_core_prints_its_own_errors_without_codes(self, monkeypatch, line, hidden):
        """A login link has to stay whole, the user may have to copy it."""
        gui = Gui(monkeypatch, {}, {})
        gui.downloader.oprinter.oprint(line)
        printed = gui.downloader.oprinter.printed[-1]
        assert printed == (line.replace("?api_token=s3cret", "?…") if hidden else line)

    def test_a_huge_error_line_of_the_core_is_cut(self, monkeypatch):
        gui = Gui(monkeypatch, {}, {})
        gui.downloader.oprinter.oprint("Download failed with exception: " + "x" * 320_000)
        assert len(gui.downloader.oprinter.printed[-1]) == fr.MAX_TEXT

    def test_the_core_shortens_its_own_errors_without_codes(self, monkeypatch):
        """Before "Download failed: ..." it keeps only what follows the last colon, the "?" is gone by then."""
        seen = []
        monkeypatch.setitem(globals(), "simplify", lambda text: seen.append(len(text)) or text.split(":")[-1].strip())
        gui = Gui(monkeypatch, {}, {})
        core = sys.modules["orpheus.music_downloader"]
        assert "s3cret" not in core.simplify_error_message("Bad gateway for https://h.example/f?exp=12:30&sig=s3cret")
        core.simplify_error_message("}" + "{" * 320_000)
        assert max(seen) <= fr.MAX_TEXT
        wrapped = core.simplify_error_message
        gui.ns["patch_download_file_for_cancellation"]()
        assert core.simplify_error_message is wrapped, "a second start of the app must not wrap it again"

    def test_errors_that_end_a_download_are_printed_without_codes(self):
        source = GUI_PY.read_text(encoding="utf-8")
        assert "Details: {hide_codes(e)}" in source and "Details: {e}" not in source
        assert "error_repr = hide_codes(repr(e))\n        tb_str_generic = hide_codes(traceback.format_exc())" in source


# --- Every line the real core prints with the text of an exception ---

#: What the core calls an exception, or its raw text, where it prints one.
RAW_ERRORS = {"e", "download_e", "error_msg", "msg", "track_error"}


def _lines_with_a_raw_error(source):
    """The core's messages with a raw error, an address with a code in its place."""
    for node in ast.walk(ast.parse(source)):
        if not (isinstance(node, ast.Call) and node.args and isinstance(node.args[0], ast.JoinedStr)):
            continue
        if getattr(node.func, "attr", getattr(node.func, "id", "")) not in ("print", "d_print", "_metadata_print"):
            continue
        if getattr(node.func, "id", "") == "print":
            continue  # Python's own print does not pass the patched printer
        parts = node.args[0].values
        if any(getattr(getattr(part, "value", None), "id", "") in RAW_ERRORS for part in parts):
            yield "".join(part.value if isinstance(part, ast.Constant)
                          else "url: /f?sig=s3cret" if getattr(part.value, "id", "") in RAW_ERRORS else "1"
                          for part in parts)


@pytest.mark.parametrize("commit", [real_app.CORE_COMMIT, real_app.RELEASED_CORE_COMMIT])
def test_no_error_line_of_the_real_core_shows_a_code(monkeypatch, tmp_path, commit):
    source = (real_app.fetch_core(tmp_path / "core", commit) / "orpheus" / "music_downloader.py").read_text(encoding="utf-8")
    lines = list(_lines_with_a_raw_error(source))
    assert any(line.startswith("Download failed with exception: ") for line in lines) and len(lines) >= 8
    gui = Gui(monkeypatch, {}, {})
    for line in lines:
        gui.downloader.oprinter.oprint(line)
    assert [line for line in gui.downloader.oprinter.printed if "s3cret" in line] == []
