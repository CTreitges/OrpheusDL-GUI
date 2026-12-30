"""What the user sets in the app is still there after a restart and reaches the core (hires/core_settings.py).

The core writes settings.json anew at every start and leaves out what it does not
know. The current one also looks for some settings in other sections than the app.
Tested with the real core, the current one and the one in release hires.17.
"""

import subprocess
import sys

import pytest
import real_app

sys.path.insert(0, str(real_app.REPO))

from hires import core_settings, existing_files  # noqa: E402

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
    # The current core has places of its own for these; there the app's values take over.
    places = {"general.disable_subscription_checks"} | {f"codec_conversion.{key}" for key in core_settings.CONVERSION}
    assert _differences(restarts["saved"], restarts["starts"][start]["stored"]) - places == set()


@pytest.mark.parametrize("start", [0, 1])
def test_the_app_shows_what_the_user_has_chosen(restarts, start):
    shown = restarts["starts"][start]["shown"]
    shown["advanced"]["conversion_flags"]["mp3"].pop("qscale:a")  # load_settings adds the default; the bitrate wins
    assert _differences(restarts["chosen"], shown) == set()


@pytest.fixture(scope="module")
def unprotected(core, tmp_path_factory):
    return _restarts(core[0], tmp_path_factory.mktemp("unprotected"), "without")


def test_without_the_protection_these_settings_are_lost(core, unprotected):
    """Why this is needed; if this fails, the core keeps them by now."""
    assert _differences(unprotected["saved"], unprotected["starts"][1]["stored"]) == core[1]


# -- The settings reach the core ---------------------------------------------

#: No core reads them, the released one neither (only its list of defaults has them).
READ_BY_NOBODY = {"advanced.cover_variance_threshold", "advanced.ignore_different_artists"}
#: Not from the downloader's settings: the core reads these from settings.json (orpheus/core.py).
READ_AT_THE_START = {"advanced.advanced_login_system", "advanced.disable_subscription_checks", "general.disabled_search_platforms"}
#: The app has other names for these.
CORE_NAMES = {"output_path": "download_path", "quality": "download_quality"}


@pytest.mark.parametrize("start", [0, 1])
def test_conversion_keeps_the_original_if_the_user_wants_that(restarts, start):
    """If the setting does not arrive, the core deletes the original."""
    assert restarts["starts"][start]["converted"]["flac"]["files"] == {"Song.flac": "original", "Song.mp3": "converted"}


def test_without_the_protection_the_current_core_does_not_convert_as_chosen(core, unprotected):
    """At the first start it converts nothing, later as in its own defaults (FLAC and AAC are not in there)."""
    converts = core[1] == APP_ONLY  # the released core reads the place the app uses, until the app is restarted
    assert [bool(start["converted"]["flac"]["calls"]) for start in unprotected["starts"]] == [converts, converts]


@pytest.mark.parametrize("start", [0, 1])
def test_conversion_uses_format_bitrate_and_ffmpeg_of_the_app(restarts, start):
    ffmpeg = restarts["chosen"]["advanced"]["ffmpeg_path"]
    converted = restarts["starts"][start]["converted"]
    assert converted["flac"]["calls"] == [{"cmd": ffmpeg, "options": {"acodec": "mp3", "audio_bitrate": "320k"}}]
    # From lossy to lossless only with "Enable Undesirable Conversions".
    assert converted["aac"]["calls"] == [{"cmd": ffmpeg, "options": {"acodec": "pcm_s16le"}}]


@pytest.mark.parametrize("start", [0, 1])
def test_the_subscription_check_stays_off(restarts, start):
    assert restarts["starts"][start]["subscription check off"] is True


def test_the_choice_survives_a_start_of_the_core_without_the_app(restarts):
    """That start drops what the app keeps under "advanced"; the core's default would delete the original."""
    after = restarts["after the core alone"]
    assert after["shown"]["advanced"]["conversion_keep_original"] is True
    assert after["converted"] == restarts["starts"][1]["converted"]
    assert after["subscription check off"] is True


@pytest.mark.parametrize("start", [0, 1])
def test_a_choice_made_without_this_app_counts(restarts, start):
    """It is only where the current core has it; the default of the app would delete the original."""
    taken = restarts["taken over"][start]
    assert taken["converted"] == restarts["starts"][start]["converted"]
    assert taken["subscription check off"] is True
    assert taken["shown"]["advanced"]["conversion_keep_original"] is True


@pytest.mark.parametrize("start", [0, 1])
def test_every_setting_of_the_app_arrives_where_the_core_looks_for_it(restarts, start):
    """Fails as well if the core moves or drops another setting, or the app gets one the core does not know."""
    downloader, schema = restarts["starts"][start]["downloader"], restarts["schema"]
    wrong = {}
    for section, values in restarts["chosen"].items():
        for key, value in values.items():
            name = f"{section}.{key}"
            if name in APP_ONLY | READ_BY_NOBODY | READ_AT_THE_START:
                continue
            if key == existing_files.SETTING:
                assert existing_files.skip_existing(downloader) is value
                continue
            core_key = CORE_NAMES.get(key, key) if section == "general" else key
            places = [place for place, keys in schema.items() if core_key in keys]
            found = [downloader.get(place, {}).get(core_key) for place in places]
            if found != [value]:
                wrong[name] = (places, found)
    assert wrong == {}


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


def test_what_the_app_has_stored_leads_for_the_subscription_check():
    stored = {"general": {"disable_subscription_checks": False}, "advanced": {"disable_subscription_checks": True}}
    _known_to_the_core({"global": stored}, {"general": {"disable_subscription_checks": False}, "advanced": {}})
    assert stored["general"] == {"disable_subscription_checks": True}


def test_the_released_core_gets_no_second_copy_of_a_setting():
    advanced = {"disable_subscription_checks": True, "conversion_keep_original": True}
    stored = {"general": {}, "advanced": advanced}
    _known_to_the_core({"global": stored}, {"general": {}, "advanced": dict.fromkeys(advanced, False)})
    assert stored == {"general": {}, "advanced": advanced}


def test_a_section_of_another_kind_stops_no_start():
    """The core replaces it with its defaults."""
    stored = {"general": [], "advanced": {"disable_subscription_checks": True}}
    _known_to_the_core({"global": stored}, {"general": {"disable_subscription_checks": False}, "advanced": {}})
    assert stored["general"] == []


def test_only_missing_settings_are_taken_over():
    stored = {"advanced": {"conversion_keep_original": False}, "general": {"disable_subscription_checks": True},
              "codec_conversion": {"conversion_keep_original": True, "ffmpeg_path": "there"}}
    core_settings.take_over(stored)
    assert stored["advanced"] == {"conversion_keep_original": False, "ffmpeg_path": "there", "disable_subscription_checks": True}


@pytest.mark.parametrize("stored", [{"advanced": None, "codec_conversion": {"ffmpeg_path": "x"}}, {"codec_conversion": 3}, {}])
def test_taking_over_from_an_odd_file_raises_nothing(stored):
    core_settings.take_over(stored)


def test_the_apps_conversion_settings_lead():
    """The core fills its own section with defaults at the first start."""
    app = dict.fromkeys(core_settings.CONVERSION, "app")
    downloader = {"advanced": app, "codec_conversion": {**dict.fromkeys(core_settings.CONVERSION, "core"), "new": "core"}}
    core_settings.add_conversion(downloader)
    assert downloader["codec_conversion"] == {**app, "new": "core"}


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
