"""What the user sets in the app is still there after a restart (hires/core_settings.py).

The core writes settings.json anew at every start and leaves out what it does not
know. Tested with the real core, the current one and the one in release hires.17.
"""

import subprocess
import sys

import pytest
import real_app

sys.path.insert(0, str(real_app.REPO))

from hires import core_settings  # noqa: E402

APP_ONLY = {
    "general.minimize_to_tray", "general.play_sound_on_finish", "codecs.target_format", "codecs.target_keep_original",
    "advanced.check_for_updates", "advanced.hide_ffmpeg_warning",
}
#: The current core has moved these to other sections, or dropped them.
MOVED = {f"advanced.{key}" for key in (
    "codec_conversions", "conversion_flags", "conversion_keep_original", "ffmpeg_path", "enable_undesirable_conversions",
    "ignore_existing_files", "disable_subscription_checks", "cover_variance_threshold", "ignore_different_artists",
)}
CORES = {"current core": (real_app.CORE_COMMIT, APP_ONLY | MOVED), "released core": (real_app.RELEASED_CORE_COMMIT, APP_ONLY)}


@pytest.fixture(scope="module", params=CORES)
def core(request, tmp_path_factory):
    commit, lost = CORES[request.param]
    return real_app.fetch_core(tmp_path_factory.mktemp("core") / "app", commit), lost


def _restarts(core_folder, folder, mode):
    return real_app.run_script("settings_restarts.py", real_app.copy_core(core_folder, folder / "app"), mode)


@pytest.fixture(scope="module")
def restarts(core, tmp_path_factory):
    return _restarts(core[0], tmp_path_factory.mktemp("restarts"), "with")


def _differences(expected, found):
    return {f"{section}.{key}" for section, values in expected.items() for key, value in values.items()
            if found.get(section, {}).get(key) != value}


@pytest.mark.parametrize("start", [0, 1])
def test_every_saved_setting_is_still_in_the_file(restarts, start):
    assert _differences(restarts["saved"], restarts["starts"][start]["stored"]) == set()


@pytest.mark.parametrize("start", [0, 1])
def test_the_app_shows_what_the_user_has_chosen(restarts, start):
    shown = restarts["starts"][start]["shown"]
    shown["advanced"]["conversion_flags"]["mp3"].pop("qscale:a")  # load_settings adds the default; the bitrate wins
    assert _differences(restarts["chosen"], shown) == set()


def test_without_the_protection_these_settings_are_lost(core, tmp_path):
    """Why this is needed; if this fails, the core keeps them by now."""
    core_folder, lost = core
    result = _restarts(core_folder, tmp_path, "without")
    assert _differences(result["saved"], result["starts"][1]["stored"]) == lost


# -- Without the core --------------------------------------------------------


def _known_to_the_core(settings, defaults):
    class Orpheus:
        def __init__(self):
            self.settings, self.default_global_settings, self.calls = settings, defaults, 0

        def update_module_storage(self):
            self.calls += 1

    core_settings.keep_settings(Orpheus)
    core_settings.keep_settings(Orpheus)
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
def test_the_core_learns_the_switch_for_existing_files_before_it_writes(stored, value):
    defaults = {"general": {"ignore_existing_files": False, "other": 1}, "advanced": {"debug_mode": False}}
    assert _known_to_the_core({"global": stored}, defaults) == {
        "general": {"ignore_existing_files": False, "other": 1},
        "advanced": {"debug_mode": False, "ignore_existing_files": value},
    }


def test_the_core_learns_stored_settings_but_keeps_its_own_defaults():
    stored = {"general": {"search_limit": 5, "minimize_to_tray": True}, "a section it does not know": {"key": 1}, "odd": 3}
    assert _known_to_the_core({"global": stored}, {"general": {"search_limit": 25}, "advanced": {}}) == {
        "general": {"search_limit": 25, "minimize_to_tray": True},
        "a section it does not know": {"key": 1},
        "advanced": {"ignore_existing_files": True},
    }


@pytest.mark.parametrize("settings", [{}, None, [1], {"global": None}, {"global": [1]}])
def test_settings_of_another_kind_raise_nothing_here(settings):
    """The released core knows the switch under advanced; it gets no second one."""
    assert _known_to_the_core(settings, {"general": {}, "advanced": {"ignore_existing_files": False}}) == {
        "general": {}, "advanced": {"ignore_existing_files": True}}


def test_gui_keeps_the_settings_wherever_it_starts_the_core():
    source = (real_app.REPO / "gui.py").read_text(encoding="utf-8")
    assert source.count("Orpheus()") == 2, "a new place that starts the core?"
    assert source.index("core_settings.keep_settings(_Orpheus)") < source.index("        Orpheus = _Orpheus\n")
    assert source.index("core_settings.keep_settings(Orpheus)") < source.index("orpheus_subprocess = Orpheus()")


def test_git_ignores_the_folder_with_settings_and_sign_ins():
    """The old rule had a comment behind the pattern, so it matched nothing."""
    for name in ("settings.json", "loginstorage.bin", "cookies.txt"):
        done = subprocess.run(["git", "-C", str(real_app.REPO), "check-ignore", "-q", f"config/{name}"], capture_output=True)
        if done.returncode == 128:
            pytest.skip("not a git checkout")
        assert done.returncode == 0, name
