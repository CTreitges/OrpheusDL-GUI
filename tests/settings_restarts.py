"""Changes every setting of the app, saves, restarts it twice and converts; run by test_core_settings.py.

    python settings_restarts.py <own copy of the core> <with|without>

The real load_settings and save_settings of gui.py and the real Orpheus() of the
core, which rewrites settings.json at every start. The conversion is the core's
own, only ffmpeg is a stand-in that writes down how it was called. Prints one
JSON object. "without" leaves out hires/core_settings.py.
"""

import contextlib
import copy
import io
import json
import sys
import types
from pathlib import Path

from real_app import App

core_folder, mode = Path(sys.argv[1]).resolve(), sys.argv[2]
app = App(core_folder)

from hires import core_settings  # noqa: E402
from orpheus.core import Orpheus  # noqa: E402
from orpheus.music_downloader import Downloader  # noqa: E402
from utils.models import CodecEnum, Oprinter  # noqa: E402

core_alone = Orpheus.update_module_storage
if mode == "with":
    core_settings.keep_settings(Orpheus)
    core_settings.keep_settings(Orpheus)  # gui.py calls it in two places
else:
    core_settings.add_conversion = lambda _settings: None

schema = {}  # the settings the core itself knows, and where
write_settings = Orpheus.update_module_storage


def update_module_storage(self):
    schema.update({section: list(values) for section, values in self.default_global_settings.items()})
    write_settings(self)


Orpheus.update_module_storage = update_module_storage

ffmpeg_file = core_folder / "own ffmpeg"  # the core tries it on macOS
ffmpeg_file.write_text("#!/bin/sh\nexit 0\n", encoding="utf-8")
ffmpeg_file.chmod(0o755)

OTHER = {
    "quality": "lossless", "explicit_content": "prefer_clean", "main_compression": "low", "external_compression": "high",
    "external_format": "jpg", "paths_m3u": "relative", "target_format": "flac", "codec_conversions": {"flac": "mp3", "aac": "wav"},
    "ffmpeg_path": str(ffmpeg_file),
    "conversion_flags": {"flac": {"compression_level": 8}, "mp3": {"audio_bitrate": "320k"}, "aac": {"audio_bitrate": "192k"},
                         "opus": {"b:a": "96k"}},
    "disabled_search_platforms": ["standin"],
}


def other(key, default):
    """A value the user could have chosen instead of the default."""
    if key in OTHER:
        value = OTHER[key]
    elif isinstance(default, bool):
        value = not default
    else:
        value = default + 7 if isinstance(default, int) else "changed"
    assert value != default, key
    return value


class FakeFfmpeg(types.ModuleType):
    Error = type("Error", (Exception,), {})

    def input(self, *_args, **_kwargs):
        return self

    def output(self, target, **options):
        self.target, self.options = Path(target), options
        return self

    def run(self, cmd, **_kwargs):
        self.calls.append({"cmd": cmd, "options": {k: v for k, v in self.options.items() if k not in ("vn", "loglevel")}})
        self.target.write_bytes(b"converted")


def convert(settings, codec):
    """The core converts a track it has just loaded: how ffmpeg is called, and which files are left."""
    ffmpeg = sys.modules["ffmpeg"] = FakeFfmpeg("ffmpeg")
    ffmpeg.calls = []
    folder = core_folder / "converted"
    folder.mkdir(exist_ok=True)
    track = folder / f"Song.{codec}"
    track.write_bytes(b"original")
    controls = {"module_list": {"standin"}, "module_settings": {}, "loaded_modules": {}, "module_loader": None}
    downloader = Downloader(settings, controls, Oprinter(), str(folder))
    downloader._convert_file_if_needed(str(track), types.SimpleNamespace(codec=CodecEnum[codec.upper()]), print)
    left = {path.name: path.read_text() for path in folder.iterdir()}
    for path in folder.iterdir():
        path.unlink()
    return {"calls": ffmpeg.calls, "files": left}


def start():
    app.load()
    orpheus = Orpheus()
    settings = copy.deepcopy(app.downloader_settings(orpheus.settings["global"]))
    return {
        "shown": copy.deepcopy(app.shown), "stored": app.stored(), "downloader": settings,
        "subscription check off": orpheus.load_module("standin").options.disable_subscription_check,
        "converted": {codec: convert(settings, codec) for codec in ("flac", "aac")},
    }


results = {}
with contextlib.redirect_stdout(io.StringIO()):
    start()
    results["chosen"] = {section: {key: other(key, default) for key, default in values.items()}
                         for section, values in app.defaults.items()}
    app.save(results["chosen"])
    results["saved"] = app.stored()
    Orpheus()  # save_settings starts the core again
    results["starts"] = [start(), start()]
    results["schema"] = schema

    if mode == "with":
        # Once "python orpheus.py" instead of the app, then the app again.
        protected, Orpheus.update_module_storage = Orpheus.update_module_storage, core_alone
        Orpheus()
        Orpheus.update_module_storage = protected
        results["after the core alone"] = start()
        app.save(results["chosen"])
        Orpheus()

        # The same choice made without this app: only where the current core has it.
        data = json.loads(app.settings_file.read_text(encoding="utf-8"))
        advanced = data["global"]["advanced"]
        data["global"]["codec_conversion"] = {key: advanced.pop(key) for key in core_settings.CONVERSION}
        data["global"]["general"]["disable_subscription_checks"] = advanced.pop("disable_subscription_checks")
        app.settings_file.write_text(json.dumps(data), encoding="utf-8")
        results["taken over"] = [start()]
        app.save()  # the app does that by itself at every start
        results["taken over"].append(start())
print(json.dumps(results))
