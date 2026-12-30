"""The release build stops if the core does not read a setting of the app (hires/settings_check.py).

Checked against the real core, the current one and the one in release hires.17.
"""

import shutil
import subprocess
import sys

import pytest
import real_app

sys.path.insert(0, str(real_app.REPO))

from hires import settings_check  # noqa: E402

CORES = {"current core": real_app.CORE_COMMIT, "released core": real_app.RELEASED_CORE_COMMIT}


@pytest.fixture(scope="module", params=CORES)
def any_core(request, tmp_path_factory):
    return real_app.fetch_core(tmp_path_factory.mktemp("core") / "app", CORES[request.param])


@pytest.fixture(scope="module")
def current_core(tmp_path_factory):
    return real_app.fetch_core(tmp_path_factory.mktemp("core") / "app")


def _app(core_folder, folder, *changes):
    """The app folder like the build puts it together; ``changes`` are (file, old, new) in the core."""
    app = real_app.copy_core(core_folder, folder / "app")
    shutil.copy(real_app.REPO / "gui.py", app)
    shutil.copytree(real_app.REPO / "hires", app / "hires", ignore=shutil.ignore_patterns("__pycache__"))
    for name, old, new in changes:
        path = app / name
        text = path.read_text(encoding="utf-8")
        assert old in text, old
        path.write_text(text.replace(old, new), encoding="utf-8")
    return app


def _build_check(app):
    """The step of the release build, as it stands there."""
    workflow = (real_app.REPO / ".github" / "workflows" / "build-release.yml").read_text(encoding="utf-8")
    assert "python -m hires.core_imports ." in workflow
    return subprocess.run([sys.executable, "-X", "utf8", "-m", "hires.core_imports", "."], cwd=app,
                          capture_output=True, text=True, encoding="utf-8", timeout=180)


def test_both_cores_read_every_setting(any_core, tmp_path):
    assert settings_check.unread_settings(_app(any_core, tmp_path)) == []


def test_it_would_have_found_the_moved_conversion_settings(current_core, tmp_path, monkeypatch):
    """The app as it was before hires/core_settings.py filled the new places as well."""
    monkeypatch.setattr(settings_check, "ALSO_FILLED", {})
    found = settings_check.unread_settings(_app(current_core, tmp_path))
    assert len(found) == 6
    assert "advanced.conversion_keep_original: the core looks under codec_conversion, the app fills advanced" in found
    assert "advanced.disable_subscription_checks: the core looks under general, the app fills advanced" in found


@pytest.mark.parametrize("changes, message", [
    ([("orpheus/core.py", '"split_metadata": False,', ""), ("orpheus/music_downloader.py", "split_metadata", "gone")],
     "formatting.split_metadata: the core has no such setting any more"),
    ([("orpheus/music_downloader.py", "'enable_zfill'", "'gone'")],
     "formatting.enable_zfill: the core has a default for it but never reads it"),
    ([("orpheus/core.py", "self.default_global_settings = {", "self.other_name = {")],
     "orpheus/core.py: default_global_settings not found (hires/core_settings.py needs it too)"),
])
def test_a_setting_the_core_drops_is_named(current_core, tmp_path, changes, message):
    assert settings_check.unread_settings(_app(current_core, tmp_path, *changes)) == [message]


@pytest.mark.parametrize("settings", ["{}", '{"globals": {}}', '{"globals": SETTINGS}'])
def test_an_app_without_its_settings_is_no_success(current_core, tmp_path, settings):
    app = _app(current_core, tmp_path)
    (app / "gui.py").write_text(f"DEFAULT_SETTINGS = {settings}\n", encoding="utf-8")
    assert "no setting was checked" in settings_check.unread_settings(app)[0]


def test_settings_it_cannot_see_are_no_success(current_core, tmp_path):
    app = _app(current_core, tmp_path)
    (app / "gui.py").write_text(
        'DEFAULT_SETTINGS = {"globals": {"general": GENERAL, "formatting": {"enable_zfill": True, **MORE}, **OTHERS}}\n',
        encoding="utf-8")
    assert settings_check.unread_settings(app) == [
        f"{name}: not written out in gui.py, so not every setting in it was checked"
        for name in ("general", "formatting", "OTHERS")]


def test_the_build_goes_on_with_the_current_core(current_core, tmp_path):
    done = _build_check(_app(current_core, tmp_path))
    assert done.returncode == 0, done.stdout + done.stderr
    assert "reads all settings of the app" in done.stdout


def test_the_build_stops_for_a_dropped_setting_that_nothing_else_notices(current_core, tmp_path):
    app = _app(current_core, tmp_path, ("orpheus/core.py", '"conversion_keep_original": False,', ""),
               ("orpheus/music_downloader.py", "'conversion_keep_original'", "'keep'"))
    done = _build_check(app)
    assert done.returncode == 1
    assert "names the OrpheusDL core no longer provides" not in done.stdout, "the older checks see nothing"
    assert "  - advanced.conversion_keep_original: the core has no such setting any more" in done.stdout


def test_the_build_names_what_is_missing_if_a_file_of_the_core_is_gone(current_core, tmp_path):
    app = _app(current_core, tmp_path)
    (app / "orpheus" / "core.py").unlink()
    done = _build_check(app)
    assert done.returncode == 1 and "Traceback" not in done.stderr, done.stderr
    assert "names the OrpheusDL core no longer provides:\n  - orpheus.core (ModuleNotFoundError" in done.stdout
    assert "  - no setting was checked (FileNotFoundError" in done.stdout


def test_every_exception_is_a_setting_of_the_app():
    tree = settings_check._assigned_dict(settings_check._parse(real_app.REPO / "gui.py"), "DEFAULT_SETTINGS")
    app = settings_check._sections(settings_check._entries(tree)["globals"])
    names = {f"{section}.{key}" for section, keys in app.items() for key in keys}
    assert set(settings_check.EXCEPTIONS) <= names
