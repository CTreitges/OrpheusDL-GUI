"""The release build's core patch (patches/), run against the real core.

Clones bascurtiz/OrpheusDL at the commit the patch was made for and does what
the build does. In CI a failed clone is a failure; elsewhere (no network) the
tests skip.
"""

import importlib.util
import os
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parent.parent
WORKFLOW = REPO / ".github" / "workflows" / "build-release.yml"
CORE_REPO = "https://github.com/bascurtiz/OrpheusDL"
CORE_NEEDS = ("aiofiles", "aiohttp", "m3u8", "mutagen", "PIL", "requests", "tqdm")

_spec = importlib.util.spec_from_file_location("core_patch_apply", REPO / "patches" / "apply.py")
core_patch = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(core_patch)


def _git(folder, *args):
    return subprocess.run(["git", "-C", str(folder), *args], capture_output=True, text=True, timeout=120)


@pytest.fixture(scope="module")
def pristine(tmp_path_factory):
    """A flat clone of the core, like the build's."""
    folder = tmp_path_factory.mktemp("core") / "app"
    folder.mkdir()
    for args in (
        ("init", "-q"),
        ("fetch", "-q", "--depth", "1", CORE_REPO, core_patch.MADE_FOR),
        ("checkout", "-q", "--detach", "FETCH_HEAD"),
    ):
        done = _git(folder, *args)
        if done.returncode:
            if os.environ.get("CI"):
                pytest.fail(f"git {args[0]}: {done.stderr}")
            pytest.skip(f"cannot get the core: {done.stderr}")
    return folder


@pytest.fixture
def core(pristine, tmp_path):
    folder = tmp_path / "app"
    shutil.copytree(pristine, folder)
    return folder


def _apply(*args):
    """The call of the build: exit code and output."""
    done = subprocess.run(
        [sys.executable, str(REPO / "patches" / "apply.py"), *map(str, args)],
        capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=300,
        env={**os.environ, "PYTHONUTF8": "0", "PYTHONIOENCODING": "cp1252"},  # like the Windows runner
    )
    return done.returncode, done.stdout + done.stderr


def _replace(path, old, new):
    raw = path.read_bytes()
    assert raw.count(old) >= 1
    path.write_bytes(raw.replace(old, new))


def _need_core_packages():
    for name in CORE_NEEDS:
        if os.environ.get("CORE_PATCH_FULL"):
            __import__(name)  # this job installs them; a skip would hide the check
        pytest.importorskip(name)


def test_the_patch_goes_into_the_core(core):
    code, output = _apply(core)
    assert code == 0, output
    assert core_patch.MADE_FOR in output
    downloader = (core / "orpheus" / "music_downloader.py").read_text(encoding="utf-8")
    assert "from orpheus.playlist_sync import" in downloader
    assert (core / "orpheus" / "playlist_sync.py").is_file()
    assert "core-playlist-sync.patch" in (core / core_patch.COMMIT_FILE).read_text(encoding="utf-8")


def test_the_patched_core_keeps_the_files_of_a_shortened_playlist(core):
    """The tests of the patch, run in the patched core, like the build does."""
    _need_core_packages()
    assert _apply(core)[0] == 0
    code, output = _apply("--test", core)
    assert code == 0, output[-3000:]
    assert f"{core_patch.TEST_COUNT} passed" in output


def test_a_core_changed_elsewhere_stops_the_build(core):
    """The patch still fits, only its tests notice."""
    _need_core_packages()
    assert _apply(core)[0] == 0
    _replace(core / "orpheus" / "music_downloader.py", b"def _create_track_location", b"def _make_track_location")
    code, output = _apply("--test", core)
    assert code == 1
    assert "::error title=Core patch::The playlist sync protection does not work" in output
    assert "failed" in output.splitlines()[-1], "the tests must have run"


def test_settings_of_the_core_cannot_skip_the_tests(core):
    _need_core_packages()
    (core / "conftest.py").write_text(
        "import pytest\n\n\ndef pytest_collection_modifyitems(items):\n"
        "    for item in items:\n        item.add_marker(pytest.mark.skip)\n", encoding="utf-8",
    )
    (core / "pytest.ini").write_text("[pytest]\naddopts = --collect-only\n", encoding="utf-8")
    assert _apply(core)[0] == 0
    code, output = _apply("--test", core)
    assert code == 0 and f"{core_patch.TEST_COUNT} passed" in output, output[-3000:]


def test_folders_above_the_core_are_not_searched(tmp_path, monkeypatch):
    """Regression: pytest walked up to the temp folder, where other programs delete folders meanwhile."""
    commands = []

    def run(command, **_kwargs):
        commands.append(command)
        return subprocess.CompletedProcess(command, 0, stdout=f"{core_patch.TEST_COUNT} passed in 1s")

    monkeypatch.setattr(core_patch.subprocess, "run", run)
    core_patch.run_tests(tmp_path)
    assert commands[0][commands[0].index("--confcutdir") + 1] == "."


@pytest.mark.parametrize("body, summary", [
    ("", "1 passed"),
    ("    import pytest\n    pytest.skip('x')\n", "1 skipped"),
    ("    assert '\\u00e4' == 'x'\n", "1 failed"),  # no UTF-8 on the Windows console
])
def test_fewer_passed_tests_than_the_patch_brings_stop_the_build(tmp_path, body, summary):
    """Needs no core: pytest itself ends with success in the first two cases."""
    (tmp_path / "tests").mkdir()
    (tmp_path / core_patch.TESTS).write_text(f"def test_one():\n    pass\n{body}", encoding="utf-8")
    code, output = _apply("--test", tmp_path)
    assert code == 1 and f"expected {core_patch.TEST_COUNT} passed tests, got: {summary}" in output


def test_a_core_changed_in_these_places_stops_the_build_and_says_why(core):
    _replace(core / "orpheus" / "music_downloader.py", b"sync_remove_orphaned = self", b"sync_remove_old = self")
    code, output = _apply(core)
    assert code == 1
    assert output.startswith("::error")
    assert core_patch.MADE_FOR in output and "does not fit core commit" in output
    assert "music_downloader.py" in output
    assert not (core / "orpheus" / "playlist_sync.py").exists()


def test_a_core_that_already_has_the_change_stops_the_build(core):
    assert _apply(core)[0] == 0
    code, output = _apply(core)
    assert code == 1 and "its own version of the change" in output


def test_a_folder_that_is_not_the_clone_itself_stops_the_build(core):
    """git apply in a subfolder skips every file and exits 0."""
    code, output = _apply(core / "utils")
    assert code == 1 and "not the top folder" in output


def test_the_patch_file_has_lf_line_ends():
    """With CRLF it does not apply to a core with LF files."""
    assert b"\r" not in core_patch.PATCH.read_bytes()


# -- The build uses it --


def _step(text, name):
    start = text.index(f"      - name: {name}\n")
    return text[start:text.index("\n      - name:", start + 1)]


def test_the_build_patches_the_fresh_core_before_the_gui_is_copied_in():
    step = _step(WORKFLOW.read_text(encoding="utf-8"), "Assemble OrpheusDL tree")
    clone = step.index('git clone --depth 1 "$ORPHEUS_REPO" app\n')
    recorded = step.index("> app/ORPHEUS_CORE_COMMIT.txt\n")
    patched = step.index("\n          python gui-src/patches/apply.py app\n")
    assert clone < recorded < patched < step.index("cp -R gui-src/. app/")
    assert "set -euo pipefail" in step


def test_the_build_runs_the_core_tests_before_it_builds():
    text = WORKFLOW.read_text(encoding="utf-8")
    step = _step(text, "Check the patched playlist sync")
    assert "PYTHONPATH=../test-tools python patches/apply.py --test .\n" in step
    assert "set -euo pipefail" in step
    assert "        if:" not in step
    position = text.index(step)
    assert text.index("pip install -r requirements.txt") < position < text.index("- name: Build with PyInstaller")
    assert "continue-on-error" not in text
