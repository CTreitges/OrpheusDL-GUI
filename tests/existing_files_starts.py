"""Starts the app's settings and the real core several times; run by test_existing_files.py.

    python existing_files_starts.py <own copy of the core> <with|without>

Uses the real load_settings and settings merge of gui.py (from the syntax tree,
gui.py builds a window) and the real Orpheus() of the core, which rewrites
settings.json at every start. Prints one JSON object. "without" leaves out
existing_files.keep_switch.
"""

import ast
import contextlib
import copy
import io
import json
import logging
import os
import platform
import sys
from pathlib import Path

core_folder, mode = Path(sys.argv[1]).resolve(), sys.argv[2]
REPO = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(core_folder), str(REPO)]
os.chdir(core_folder)
SETTINGS = core_folder / "config" / "settings.json"

module = core_folder / "modules" / "standin"  # the core refuses to start without a module
module.mkdir()
(module / "__init__.py").write_text("", encoding="utf-8")
(module / "interface.py").write_text(
    "from utils.models import *\n"
    "module_information = ModuleInformation(service_name='Standin', module_supported_modes=ModuleModes.download,\n"
    "                                       flags=ModuleFlags.hidden, netlocation_constant='standin')\n",
    encoding="utf-8",
)

source = (REPO / "gui.py").read_text(encoding="utf-8")
tree = ast.parse(source)
app = {
    "os": os, "sys": sys, "json": json, "copy": copy, "platform": platform, "logging": logging,
    "current_settings": {}, "CONFIG_FILE_PATH": str(SETTINGS), "CONFIG_FILE_NAME": "settings.json",
    "_DATA_DIR": str(core_folder), "_SCRIPT_DIR": str(core_folder), "find_system_ffmpeg": lambda: (False, None),
    "_repair_ffmpeg_path_in_settings": lambda *_a, **_k: None,
}


def execute(nodes):
    exec(compile(ast.Module(body=nodes, type_ignores=[]), "gui.py", "exec"), app)


execute([n for n in tree.body
         if isinstance(n, ast.FunctionDef) and n.name in ("deep_merge", "load_settings", "migrate_track_filename_format")
         or isinstance(n, ast.Assign) and getattr(n.targets[0], "id", "") in ("LEGACY_NUMBERED_TRACK_FORMATS", "UNNUMBERED_TRACK_FORMAT")])
execute([next(n for n in ast.walk(tree) if isinstance(n, ast.Assign) and getattr(n.targets[0], "id", "") == "DEFAULT_SETTINGS"
              and isinstance(n.value, ast.Dict) and len(n.value.keys) >= 2)])
run_download = next(n for n in tree.body if isinstance(n, ast.FunctionDef) and n.name == "run_download_in_thread")
merge = next(n for n in ast.walk(run_download) if isinstance(n, ast.For) and getattr(n.target, "id", "") == "section_key")

from hires import existing_files  # noqa: E402
from orpheus.core import Orpheus  # noqa: E402

if mode == "with":
    existing_files.keep_switch(Orpheus)
    existing_files.keep_switch(Orpheus)  # gui.py calls it in two places


def write_switch(value):
    """What the app saves; None: the key is gone."""
    data = json.loads(SETTINGS.read_text(encoding="utf-8"))
    for section in ("general", "advanced"):
        data["global"].setdefault(section, {}).pop("ignore_existing_files", None)
    if value is not None:
        data["global"]["advanced"]["ignore_existing_files"] = value
    SETTINGS.write_text(json.dumps(data), encoding="utf-8")


def start():
    app["current_settings"] = {}
    app["load_settings"]()
    orpheus = Orpheus()
    stored = orpheus.settings.get("global", {})
    app.update(fresh_global_settings=stored, downloader_settings={},
               all_section_keys=set(stored) | set(app["DEFAULT_SETTINGS"]["globals"]))
    execute([merge])
    note = existing_files.apply_switch(app["downloader_settings"], stored)
    return {
        "shown": app["current_settings"]["globals"]["advanced"]["ignore_existing_files"],
        "skip": existing_files.skip_existing(app["downloader_settings"]),
        "note": bool(note),
    }


results = {}
with contextlib.redirect_stdout(io.StringIO()):
    results["fresh"] = [start(), start()]
    for name, value in (("on", True), ("off", False)):
        write_switch(value)
        results[name] = [start(), start(), start()]
    write_switch(None)
    app["current_settings"] = {}
    results["gone"] = [start()]
    results["other settings"] = json.loads(SETTINGS.read_text(encoding="utf-8"))["global"]["general"]["search_limit"]
print(json.dumps(results))
