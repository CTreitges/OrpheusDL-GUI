"""Start of the Orpheus engine (gui.py, run_async_init): its thread must not touch Tk.

run_async_init runs in a worker thread that starts before app.mainloop(). Tk may
only be used from the main thread; app.after() from another thread fails while
the main loop does not run yet ("main thread is not in main loop"). Then the
buttons stay disabled or the init error is never shown. The thread leaves its UI
steps behind and update_log_area (main thread) schedules them, like the FFmpeg
dialog (tests/test_ffmpeg_setup.py, TestWarningDialog).
"""

from __future__ import annotations

import ast
import time
from pathlib import Path

GUI_PY = Path(__file__).resolve().parents[1] / "gui.py"


class FakeApp:
    """Tk around app.mainloop(): before it runs, every call from the start thread
    fails like the real one."""

    def __init__(self):
        self.loop_running = False
        self.calls_before_loop = 0
        self.scheduled = []

    def _tk_call(self):
        if not self.loop_running:
            self.calls_before_loop += 1
            raise RuntimeError("main thread is not in main loop")

    def winfo_exists(self):
        self._tk_call()
        return True

    def after(self, ms, func):
        self._tk_call()
        self.scheduled.append((ms, func))


class FakeButton:
    def __init__(self):
        self.state = "disabled"

    def winfo_exists(self):
        return True

    def configure(self, state):
        self.state = state


def _tree():
    return ast.parse(GUI_PY.read_text(encoding="utf-8"))


def load_start(*, init_ok):
    """run_async_init (nested in the start code) plus, if gui.py has them, the
    top-level names it hands its UI steps through."""
    tree = _tree()
    start = next(n for n in ast.walk(tree) if isinstance(n, ast.FunctionDef) and n.name == "run_async_init")
    handover = [n for n in tree.body
                if (isinstance(n, ast.FunctionDef) and n.name == "_open_pending_init_ui")
                or (isinstance(n, ast.Assign) and any(
                    isinstance(t, ast.Name) and t.id == "_init_ui_pending" for t in n.targets))]
    app = FakeApp()
    namespace = {
        "app": app,
        "time": time,
        "_settings_just_created": False,
        "initialize_orpheus": lambda: init_ok,
        "load_settings": lambda: None,
        "download_button": FakeButton(),
        "search_button": FakeButton(),
    }
    exec(compile(ast.Module(body=handover + [start], type_ignores=[]), str(GUI_PY), "exec"), namespace)
    return namespace, app


def start_then_poll(namespace, app):
    """The thread runs before the main loop; then update_log_area polls once."""
    namespace["run_async_init"]()
    app.loop_running = True
    namespace.get("_open_pending_init_ui", lambda app: None)(app)


class TestStartThread:
    def test_no_tk_call_before_the_main_loop(self):
        for init_ok in (True, False):
            namespace, app = load_start(init_ok=init_ok)
            namespace["run_async_init"]()
            assert app.calls_before_loop == 0

    def test_buttons_are_enabled_once_the_loop_runs(self):
        namespace, app = load_start(init_ok=True)
        start_then_poll(namespace, app)
        steps = {func.__name__: ms for ms, func in app.scheduled}
        assert steps == {"enable_buttons": 0, "refresh_dropdowns": 100}
        dict((func.__name__, func) for _, func in app.scheduled)["enable_buttons"]()
        assert namespace["download_button"].state == "normal"
        assert namespace["search_button"].state == "normal"

    def test_init_error_is_shown_once_the_loop_runs(self):
        namespace, app = load_start(init_ok=False)
        start_then_poll(namespace, app)
        assert [func.__name__ for _, func in app.scheduled] == ["show_init_error"]

    def test_each_step_is_scheduled_only_once(self):
        namespace, app = load_start(init_ok=True)
        start_then_poll(namespace, app)
        namespace["_open_pending_init_ui"](app)
        assert len(app.scheduled) == 2


def test_update_log_area_hands_over_the_start_steps():
    update = next(n for n in _tree().body if isinstance(n, ast.FunctionDef) and n.name == "update_log_area")
    called = {n.func.id for n in ast.walk(update) if isinstance(n, ast.Call) and isinstance(n.func, ast.Name)}
    assert "_open_pending_init_ui" in called


def load_init(tmp_path, *, orpheus_available=True, orpheus_error=None):
    """initialize_orpheus (runs in the start thread) with its error paths, plus
    the hand-over names and _init_error_ui if gui.py has them."""
    tree = _tree()
    names = {"initialize_orpheus", "_open_pending_init_ui", "_init_error_ui"}
    nodes = [n for n in tree.body
             if (isinstance(n, ast.FunctionDef) and n.name in names)
             or (isinstance(n, ast.Assign) and any(
                 isinstance(t, ast.Name) and t.id == "_init_ui_pending" for t in n.targets))]
    shown = []

    def orpheus():
        raise orpheus_error

    app = FakeApp()
    namespace = {
        "os": __import__("os"),
        "traceback": __import__("traceback"),
        "app": app,
        "ORPHEUS_AVAILABLE": orpheus_available,
        "_import_orpheus_modules": lambda: None,
        "_DATA_DIR": str(tmp_path),
        "_SCRIPT_DIR": str(tmp_path),
        "DATA_DIR": str(tmp_path),
        "current_settings": {},
        "locate_ffmpeg": lambda configured, extra_search_dirs: None,
        "_ffmpeg_search_directories": lambda: [],
        "orpheus_instance": None,
        "Orpheus": orpheus,
        "download_button": FakeButton(),
        "search_button": FakeButton(),
        "show_centered_messagebox": lambda title, message, dialog_type="info": shown.append((title, message)),
    }
    for button in ("download_button", "search_button"):
        namespace[button].state = "normal"
    exec(compile(ast.Module(body=nodes, type_ignores=[]), str(GUI_PY), "exec"), namespace)
    return namespace, app, shown


class TestInitErrors:
    """initialize_orpheus runs in the start thread too: its error messages wait for the main loop."""

    def run_before_loop(self, namespace, app):
        cwd = __import__("os").getcwd()
        try:
            assert namespace["initialize_orpheus"]() is False
        finally:
            __import__("os").chdir(cwd)
        assert app.calls_before_loop == 0
        app.loop_running = True
        namespace.get("_open_pending_init_ui", lambda app: None)(app)
        for _, step in app.scheduled:
            step()

    def test_no_modules_message_reaches_the_user(self, tmp_path):
        namespace, app, shown = load_init(tmp_path, orpheus_error=SystemExit(1))
        self.run_before_loop(namespace, app)
        assert [title for title, _ in shown] == ["Initialization Error"]
        assert "No download modules are installed" in shown[0][1]
        assert namespace["download_button"].state == "disabled"
        assert namespace["search_button"].state == "disabled"

    def test_engine_error_names_the_cause(self, tmp_path):
        namespace, app, shown = load_init(tmp_path, orpheus_error=ValueError("bad settings.json"))
        self.run_before_loop(namespace, app)
        assert len(shown) == 1 and "bad settings.json" in shown[0][1]

    def test_missing_library_message_reaches_the_user(self, tmp_path):
        namespace, app, shown = load_init(tmp_path, orpheus_available=False)
        self.run_before_loop(namespace, app)
        assert len(shown) == 1 and "Orpheus library components are missing" in shown[0][1]
        assert namespace["download_button"].state == "disabled"

    def test_missing_data_folder_message_reaches_the_user(self, tmp_path):
        namespace, app, shown = load_init(tmp_path)
        namespace["_DATA_DIR"] = str(tmp_path / "gone")
        self.run_before_loop(namespace, app)
        assert len(shown) == 1 and "is not a valid directory" in shown[0][1]
