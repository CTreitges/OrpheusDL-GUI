"""Starts the app's settings and the real core several times; run by test_existing_files.py.

    python existing_files_starts.py <own copy of the core> <with|without>

Uses the real load_settings, save_settings and settings merge of gui.py and the
real Orpheus() of the core, which rewrites settings.json at every start. Prints
one JSON object. "without" leaves out hires/core_settings.py.
"""

import contextlib
import io
import json
import sys
from pathlib import Path

from real_app import App

core_folder, mode = Path(sys.argv[1]).resolve(), sys.argv[2]
app = App(core_folder)

from hires import core_settings, existing_files  # noqa: E402
from orpheus.core import Orpheus  # noqa: E402

if mode == "with":
    core_settings.keep_settings(Orpheus)


def write_switch(value):
    """What the app saves; None: the key is gone."""
    data = json.loads(app.settings_file.read_text(encoding="utf-8"))
    for section in ("general", "advanced"):
        data["global"].setdefault(section, {}).pop("ignore_existing_files", None)
    if value is not None:
        data["global"]["advanced"]["ignore_existing_files"] = value
    app.settings_file.write_text(json.dumps(data), encoding="utf-8")


def start(save=False):
    app.load()
    orpheus = Orpheus()
    stored = orpheus.settings.get("global", {})
    downloader_settings = app.downloader_settings(stored)
    note = existing_files.apply_switch(downloader_settings, stored)
    if save:
        app.save()  # some other setting; the shown switch is written as well
    return {
        "shown": app.shown["advanced"]["ignore_existing_files"],
        "skip": existing_files.skip_existing(downloader_settings),
        "note": bool(note),
    }


results = {}
with contextlib.redirect_stdout(io.StringIO()):
    results["fresh"] = [start(), start()]
    for name, value in (("on", True), ("off", False)):
        write_switch(value)
        results[name] = [start(), start(), start()]
    write_switch(None)
    results["gone"] = [start(), start(), start()]
    write_switch(None)
    results["gone, then saved"] = [start(save=True), start(), start()]
    app.settings_file.write_text("{broken", encoding="utf-8")
    results["broken file"] = [start(save=True), start(), start()]
print(json.dumps(results))
