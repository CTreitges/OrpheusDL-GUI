"""Copying text never runs it as a command (security audit 2026-12-09, finding O-3).

On Windows ``_copy_to_system_clipboard`` started
``powershell -command Set-Clipboard -Value <text>``. PowerShell joins everything
after ``-command`` into one script, so the copied text was program text: a
semicolon, ``$( )``, ``|`` or ``&`` in an address ran the rest with the user's
rights, addresses with ``&`` could not be copied at all and copied passwords
stood in a process command line.

The text now goes straight to the Windows clipboard, without any helper
process. gui.py cannot be imported in a test (it builds a window), so the real
functions are executed from the syntax tree. The Windows branch runs here on
any system against a stand-in for the Windows clipboard calls; the last test
uses the real Windows clipboard and runs on Windows only.
"""

from __future__ import annotations

import ast
import ctypes
import os
import platform
import shutil
import stat
import subprocess
import time
import types

import pytest

REPO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
GUI_PY = os.path.join(REPO, "gui.py")

CF_UNICODETEXT = 13


def _copy_function(system, processes=subprocess):
    """The real ``_copy_to_system_clipboard`` from gui.py, made to believe it runs on ``system``."""
    with open(GUI_PY, encoding="utf-8") as handle:
        tree = ast.parse(handle.read())
    wanted = ("_set_windows_clipboard", "_copy_to_system_clipboard")
    functions = [n for n in tree.body if isinstance(n, ast.FunctionDef) and n.name in wanted]
    namespace = {"os": os, "subprocess": processes, "platform": types.SimpleNamespace(system=lambda: system)}
    exec(compile(ast.Module(body=functions, type_ignores=[]), GUI_PY, "exec"), namespace)
    return namespace["_copy_to_system_clipboard"]


def _no_process_allowed(*_args, **_kwargs):
    raise AssertionError("copying on Windows started a process")


class _Call:
    """One Windows function: callable, and takes ``argtypes``/``restype`` like a ctypes function."""

    def __init__(self, call):
        self._call = call

    def __call__(self, *args):
        return self._call(*args)


class FakeWindowsClipboard:
    """Stands in for user32 and kernel32: records the calls and keeps what was put on the clipboard."""

    def __init__(self, opens=True, opens_after=0):
        self.calls = []
        self.content = None
        self._buffers = {}
        self._refusals_left = opens_after
        self._opens = opens
        self.OpenClipboard = _Call(self._open)
        self.EmptyClipboard = _Call(lambda: self._note("EmptyClipboard", 1))
        self.CloseClipboard = _Call(lambda: self._note("CloseClipboard", 1))
        self.GlobalAlloc = _Call(self._allocate)
        self.GlobalLock = _Call(lambda handle: handle)
        self.GlobalUnlock = _Call(lambda _handle: 1)
        self.GlobalFree = _Call(lambda _handle: self._note("GlobalFree", 0))
        self.SetClipboardData = _Call(self._set)

    def _note(self, name, result):
        self.calls.append(name)
        return result

    def _open(self, _window):
        self.calls.append("OpenClipboard")
        if self._refusals_left > 0:
            self._refusals_left -= 1
            return 0
        return 1 if self._opens else 0

    def _allocate(self, _flags, size):
        buffer = ctypes.create_string_buffer(size)
        self._buffers[ctypes.addressof(buffer)] = buffer
        return ctypes.addressof(buffer)

    def _set(self, clipboard_format, handle):
        self.calls.append("SetClipboardData")
        self.content = (clipboard_format, self._buffers[handle].raw)
        return handle

    def library(self, _name, **_options):
        return self

    @property
    def text(self):
        clipboard_format, raw = self.content
        assert clipboard_format == CF_UNICODETEXT
        assert raw[-2:] == b"\x00\x00"  # Windows reads up to the terminating zero
        return raw[:-2].decode("utf-16-le")


@pytest.fixture
def windows(monkeypatch):
    """A stand-in Windows clipboard; any process the copy would start fails the test."""
    clipboard = FakeWindowsClipboard()
    monkeypatch.setattr(ctypes, "WinDLL", clipboard.library, raising=False)
    clipboard.copy = _copy_function("Windows", types.SimpleNamespace(Popen=_no_process_allowed))
    return clipboard


@pytest.mark.parametrize("text", [
    "https://example.com/track?id=1&session=2",
    "abc; New-Item orpheus-copy-test.txt",
    "$(Remove-Item x) | Out-File y `whoami` \"quoted\" 'single'",
    "Übergröße – 日本語 🎵",
    "-Value",
])
def test_copy_puts_exactly_the_text_on_the_windows_clipboard(windows, text):
    assert windows.copy(text) is True

    assert windows.text == text
    assert windows.calls == ["OpenClipboard", "EmptyClipboard", "SetClipboardData", "CloseClipboard"]


@pytest.mark.parametrize("text", ["first line\nsecond line\n", "first line\r\nsecond line\r\n"])
def test_copied_lines_end_the_windows_way(windows, text):
    """With bare line feeds, classic Windows text fields show one long line."""
    assert windows.copy(text) is True

    assert windows.text == "first line\r\nsecond line\r\n"


def test_copy_reports_failure_when_the_clipboard_is_busy(monkeypatch):
    """Callers fall back to the Tk clipboard on False, so a clipboard another program holds must not raise."""
    busy = FakeWindowsClipboard(opens=False)
    monkeypatch.setattr(ctypes, "WinDLL", busy.library, raising=False)

    assert _copy_function("Windows")("some text") is False

    assert set(busy.calls) == {"OpenClipboard"}  # nothing emptied, nothing closed that was never opened
    assert len(busy.calls) > 1  # it asked again before giving up


def test_copy_waits_out_a_clipboard_that_is_held_for_a_moment(monkeypatch):
    held = FakeWindowsClipboard(opens_after=2)
    monkeypatch.setattr(ctypes, "WinDLL", held.library, raising=False)

    assert _copy_function("Windows")("some text") is True

    assert held.text == "some text"
    assert held.calls == ["OpenClipboard"] * 3 + ["EmptyClipboard", "SetClipboardData", "CloseClipboard"]


def test_handles_are_declared_pointer_sized(windows):
    """Without these declarations ctypes cuts a 64-bit handle to 32 bits: the copy then fails or crashes on Windows."""
    from ctypes import wintypes

    windows.copy("some text")

    assert windows.GlobalAlloc.restype is wintypes.HGLOBAL
    assert windows.GlobalAlloc.argtypes == [wintypes.UINT, ctypes.c_size_t]
    assert windows.GlobalLock.restype is wintypes.LPVOID
    assert windows.GlobalLock.argtypes == [wintypes.HGLOBAL]
    assert windows.GlobalUnlock.argtypes == [wintypes.HGLOBAL]
    assert windows.GlobalFree.argtypes == [wintypes.HGLOBAL]
    assert windows.SetClipboardData.restype is wintypes.HANDLE
    assert windows.SetClipboardData.argtypes == [wintypes.UINT, wintypes.HANDLE]
    assert windows.OpenClipboard.argtypes == [wintypes.HWND]


def test_copy_reports_failure_without_the_windows_calls(monkeypatch):
    def missing(_name, **_options):
        raise OSError("no such library")

    monkeypatch.setattr(ctypes, "WinDLL", missing, raising=False)

    assert _copy_function("Windows")("some text") is False


@pytest.mark.skipif(os.name == "nt", reason="the stand-in for powershell is a shell script")
def test_copied_text_is_never_run_as_a_command(tmp_path, monkeypatch):
    """With a real PowerShell on the search path: text that reached it as a command would really run.

    ``powershell`` is a stand-in that records its arguments and hands over to the real PowerShell if this
    machine has one. The only command in the text creates an empty marker file in the test's own folder.
    """
    real = shutil.which("pwsh")
    arguments = tmp_path / "powershell-arguments.txt"
    marker = tmp_path / "was-executed.txt"
    search_path = tmp_path / "bin"
    search_path.mkdir()
    stand_in = search_path / "powershell"
    hand_over = f'exec "{real}" "$@"\n' if real else ""
    stand_in.write_text(f'#!/bin/sh\nprintf "%s\\n" "$@" >> "{arguments}"\n{hand_over}', encoding="utf-8")
    stand_in.chmod(stand_in.stat().st_mode | stat.S_IXUSR)
    monkeypatch.setenv("PATH", f"{search_path}{os.pathsep}{os.environ['PATH']}")
    monkeypatch.setattr(ctypes, "WinDLL", FakeWindowsClipboard().library, raising=False)

    _copy_function("Windows")(f"harmless text; New-Item -ItemType File -Path '{marker}'")

    if real and arguments.exists():
        # PowerShell got the text. Give it time to run it, so the failure says what really happened.
        deadline = time.monotonic() + 30
        while not marker.exists() and time.monotonic() < deadline:
            time.sleep(0.25)
    assert not marker.exists(), "PowerShell ran the copied text as a command (the marker file was created)"
    assert not arguments.exists(), (
        "the copied text was put on a PowerShell command line: "
        + arguments.read_text(encoding="utf-8").replace("\n", " ")
    )


def test_gui_starts_no_powershell():
    """Guard: gui.py has no use for PowerShell; a new one would bring the command line back.

    Every text in the code counts, also a command string for ``shell=True`` and the fixed parts of an f-string.
    """
    with open(GUI_PY, encoding="utf-8") as handle:
        tree = ast.parse(handle.read())
    found = [
        f"gui.py:{node.lineno} {node.value!r}"
        for node in ast.walk(tree)
        if isinstance(node, ast.Constant) and isinstance(node.value, str)
        and any(name in node.value.lower() for name in ("powershell", "pwsh"))
    ]

    assert found == []


@pytest.mark.skipif(platform.system() != "Windows", reason="needs the real Windows clipboard")
def test_the_windows_clipboard_holds_exactly_the_copied_text(tmp_path):
    """The real thing, in the situation of the app: this process's own Tk window holds the clipboard.

    A helper process (clip.exe, PowerShell) then waits for this window to let go, while the window's thread
    waits for the helper: two seconds of frozen window per copy. The direct call has no such wait.
    """
    tkinter = pytest.importorskip("tkinter")
    try:
        root = tkinter.Tk()
    except tkinter.TclError as exc:
        pytest.skip(f"no window system: {exc}")
    marker = tmp_path / "was-executed.txt"
    text = f"Übergröße 🎵 https://example.com/?a=1&b=2; New-Item -ItemType File -Path '{marker}'\nsecond line"
    try:
        root.withdraw()
        try:
            root.clipboard_clear()
            root.clipboard_append("probe")
            root.update()
            usable = root.clipboard_get() == "probe"
        except tkinter.TclError:
            usable = False
        if not usable:
            pytest.skip("this session has no clipboard")

        copy = _copy_function("Windows")
        started = time.monotonic()
        assert copy(text) is True
        assert time.monotonic() - started < 1

        # Tk learns that it lost the clipboard only when it handles its events; before that it
        # would answer from its own memory.
        root.update()
        # Tk may hand the line end back either way; the text itself must be exact.
        assert root.clipboard_get().replace("\r\n", "\n") == text
        assert not marker.exists()
    finally:
        root.destroy()
