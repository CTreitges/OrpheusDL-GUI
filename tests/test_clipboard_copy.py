"""Copying text never runs it as a command (security audit 2026-12-09, finding O-3).

On Windows ``_copy_to_system_clipboard`` started
``powershell -command Set-Clipboard -Value <text>``. PowerShell joins everything
after ``-command`` into one script, so the copied text was program text: a
semicolon, ``$( )``, ``|`` or ``&`` in an address ran the rest with the user's
rights, addresses with ``&`` could not be copied at all and copied passwords
stood in a process command line.

gui.py cannot be imported in a test (it builds a window), so the real function
is executed from the syntax tree. The Windows branch runs here on any system:
``clip.exe`` and ``powershell`` are stand-ins that record how they were started.
One test puts the real PowerShell behind the stand-in, if this machine has one;
the last test uses the real Windows clipboard and runs on Windows only.
"""

from __future__ import annotations

import ast
import os
import platform
import shutil
import stat
import subprocess
import sys
import time
import types

import pytest

REPO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
GUI_PY = os.path.join(REPO, "gui.py")

posix_only = pytest.mark.skipif(os.name == "nt", reason="the stand-ins for clip.exe and powershell are shell scripts")


def _copy_function(system):
    """The real ``_copy_to_system_clipboard`` from gui.py, made to believe it runs on ``system``."""
    with open(GUI_PY, encoding="utf-8") as handle:
        tree = ast.parse(handle.read())
    function = next(n for n in tree.body
                    if isinstance(n, ast.FunctionDef) and n.name == "_copy_to_system_clipboard")
    namespace = {"os": os, "subprocess": subprocess, "platform": types.SimpleNamespace(system=lambda: system)}
    exec(compile(ast.Module(body=[function], type_ignores=[]), GUI_PY, "exec"), namespace)
    return namespace["_copy_to_system_clipboard"]


def _script(path, text):
    path.write_text(text, encoding="utf-8")
    path.chmod(path.stat().st_mode | stat.S_IXUSR)


def _powershell_stand_in(box, real=""):
    """A ``powershell`` on the search path that records its arguments and, if ``real`` is given, hands over to it."""
    hand_over = f'exec "{real}" "$@"\n' if real else ""
    _script(box.search_path / "powershell",
            f'#!/bin/sh\nprintf "%s\\n" "$@" >> "{box.powershell_arguments}"\n{hand_over}')


@pytest.fixture
def windows(tmp_path, monkeypatch):
    """A stand-in Windows: ``%SystemRoot%\\System32\\clip.exe`` and a ``powershell`` on the search path.

    Both only record how they were started; nothing a test copies is run.
    """
    system32 = tmp_path / "Windows" / "System32"
    system32.mkdir(parents=True)
    box = types.SimpleNamespace(
        clip_arguments=tmp_path / "clip-arguments.txt",
        clip_input=tmp_path / "clip-input.bin",
        powershell_arguments=tmp_path / "powershell-arguments.txt",
        marker=tmp_path / "was-executed.txt",
        search_path=tmp_path / "bin",
    )
    _script(system32 / "clip.exe",
            f'#!/bin/sh\nprintf "%s\\n" "$#" "$@" > "{box.clip_arguments}"\ncat > "{box.clip_input}"\n')
    box.search_path.mkdir()
    _powershell_stand_in(box)
    monkeypatch.setenv("SystemRoot", str(tmp_path / "Windows"))
    monkeypatch.setenv("PATH", f"{box.search_path}{os.pathsep}{os.environ['PATH']}")
    box.copy = _copy_function("Windows")
    return box


@posix_only
@pytest.mark.parametrize("text", [
    "https://example.com/track?id=1&session=2",
    "abc; New-Item orpheus-copy-test.txt",
    "$(Remove-Item x) | Out-File y `whoami` \"quoted\" 'single'",
    "Übergröße – 日本語 🎵",
    "-Value",
])
def test_copy_hands_the_text_to_clip_on_stdin_only(windows, text):
    assert windows.copy(text) is True

    # No argument at all: nothing of the text is part of a command line.
    assert windows.clip_arguments.read_text(encoding="utf-8") == "0\n"
    copied = windows.clip_input.read_bytes()
    assert copied[:2] == b"\xff\xfe"  # the mark that makes clip.exe read Unicode instead of the OEM code page
    assert copied[2:].decode("utf-16-le") == text
    assert not windows.powershell_arguments.exists()


@posix_only
@pytest.mark.parametrize("text", ["first line\nsecond line\n", "first line\r\nsecond line\r\n"])
def test_copied_lines_end_the_windows_way(windows, text):
    """clip.exe stores the bytes as they come; with bare line feeds, classic Windows text fields show one long line."""
    assert windows.copy(text) is True

    assert windows.clip_input.read_bytes()[2:].decode("utf-16-le") == "first line\r\nsecond line\r\n"


@posix_only
def test_copied_text_is_never_run_as_a_command(windows):
    """With a real PowerShell behind the stand-in: text that reached it as a command would really run.

    The only command in the text creates an empty marker file in the test's own folder.
    """
    real = shutil.which("pwsh")
    if real:
        _powershell_stand_in(windows, real)
    text = f"harmless text; New-Item -ItemType File -Path '{windows.marker}'"

    windows.copy(text)

    if real and windows.powershell_arguments.exists():
        # PowerShell got the text. Give it time to run it, so the failure says what really happened.
        deadline = time.monotonic() + 30
        while not windows.marker.exists() and time.monotonic() < deadline:
            time.sleep(0.25)
    assert not windows.marker.exists(), "PowerShell ran the copied text as a command (the marker file was created)"
    assert not windows.powershell_arguments.exists(), (
        "the copied text was put on a PowerShell command line: "
        + windows.powershell_arguments.read_text(encoding="utf-8").replace("\n", " ")
    )


def test_copy_reports_failure_when_clip_is_missing(tmp_path, monkeypatch):
    """Callers fall back to the Tk clipboard on False, so a missing clip.exe must not raise."""
    monkeypatch.setenv("SystemRoot", str(tmp_path / "no-windows-here"))

    assert _copy_function("Windows")("some text") is False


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

        assert _copy_function("Windows")(text) is True

        # Tk may hand the line end back either way; the text itself must be exact.
        assert root.clipboard_get().replace("\r\n", "\n") == text
        assert not marker.exists()
    finally:
        root.destroy()
