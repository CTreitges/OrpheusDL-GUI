"""Changes every setting of the app, saves and restarts it twice; run by test_core_settings.py.

    python settings_restarts.py <own copy of the core> <with|without>

The real load_settings and save_settings of gui.py and the real Orpheus() of the
core, which rewrites settings.json at every start. Prints one JSON object.
"without" leaves out hires/core_settings.py.
"""

import contextlib
import copy
import io
import json
import sys
from pathlib import Path

from real_app import App

core_folder, mode = Path(sys.argv[1]).resolve(), sys.argv[2]
app = App(core_folder)

from orpheus.core import Orpheus  # noqa: E402

if mode == "with":
    from hires import core_settings

    core_settings.keep_settings(Orpheus)
    core_settings.keep_settings(Orpheus)  # gui.py calls it in two places

OTHER = {
    "quality": "lossless", "explicit_content": "prefer_clean", "main_compression": "low", "external_compression": "high",
    "external_format": "jpg", "paths_m3u": "relative", "target_format": "flac", "codec_conversions": {"flac": "mp3", "wav": "alac"},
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


def start():
    app.load()
    Orpheus()
    return {"shown": copy.deepcopy(app.shown), "stored": app.stored()}


results = {}
with contextlib.redirect_stdout(io.StringIO()):
    start()
    results["chosen"] = {section: {key: other(key, default) for key, default in values.items()}
                         for section, values in app.defaults.items()}
    app.save(results["chosen"])
    results["saved"] = app.stored()
    Orpheus()  # save_settings starts the core again
    results["starts"] = [start(), start()]
print(json.dumps(results))
