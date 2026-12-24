"""The app's own settings code together with the real core, without a window.

gui.py cannot be imported (it builds a window), so its functions run from the
syntax tree. Used by the scripts that run in a process of their own
(existing_files_starts.py, settings_restarts.py); :func:`fetch_core` and
:func:`run_script` are for the tests that start them.
"""

import ast
import copy
import json
import logging
import os
import platform
import shutil
import subprocess
import sys
import traceback
import types
from pathlib import Path

REPO = Path(__file__).resolve().parents[1]
CORE_REPO = "https://github.com/bascurtiz/OrpheusDL"
CORE_COMMIT = "b429eaf34bf6526e9e6ea97defbab705b495e622"
#: The core in release v2.0.3-hires.17.
RELEASED_CORE_COMMIT = "d8f339e497b414ed60080fff1cdd63a90f46b285"
CORE_NEEDS = ("aiofiles", "aiohttp", "mutagen", "PIL", "requests", "tqdm")

_FUNCTIONS = ("deep_merge", "load_settings", "migrate_track_filename_format", "save_settings", "validate_codec_conversions")
_CONSTANTS = ("LEGACY_NUMBERED_TRACK_FORMATS", "UNNUMBERED_TRACK_FORMAT")


# -- For the tests -----------------------------------------------------------


def fetch_core(folder, commit=CORE_COMMIT):
    """The core at ``commit`` in ``folder``. In CI a missing core or package is a failure, elsewhere a skip."""
    import pytest

    for name in CORE_NEEDS:
        if os.environ.get("CORE_TESTS"):
            __import__(name)  # this CI job installs them; a skip would hide the check
        pytest.importorskip(name)
    folder.mkdir()
    for args in (("init", "-q"), ("fetch", "-q", "--depth", "1", CORE_REPO, commit), ("checkout", "-q", "FETCH_HEAD")):
        done = subprocess.run(["git", "-C", str(folder), *args], capture_output=True, text=True, timeout=120)
        if done.returncode:
            if os.environ.get("CI"):
                pytest.fail(f"git {args[0]}: {done.stderr}")
            pytest.skip(f"cannot get the core: {done.stderr}")
    return folder


def copy_core(core_folder, folder):
    """A copy for one run: the app and the core write into it."""
    return shutil.copytree(core_folder, folder, ignore=shutil.ignore_patterns(".git"))


def run_script(name, *args):
    """Runs tests/<name> in a process of its own and returns the JSON object it prints last."""
    done = subprocess.run(
        [sys.executable, "-X", "utf8", str(REPO / "tests" / name), *map(str, args)],
        capture_output=True, text=True, encoding="utf-8", timeout=180,
    )
    assert done.returncode == 0, done.stdout[-1500:] + done.stderr[-3000:]
    return json.loads(done.stdout.strip().splitlines()[-1])


# -- For the scripts ---------------------------------------------------------


class Variable:
    """tkinter's variables, as far as saving needs them."""

    def __init__(self, value=""):
        self.value = value

    def get(self):
        return self.value

    def set(self, value):
        self.value = value


class StringVar(Variable):
    pass


class BooleanVar(Variable):
    pass


class App:
    """gui.py's settings functions in ``names``, working on an own copy of the core."""

    def __init__(self, core_folder):
        self.settings_file = core_folder / "config" / "settings.json"
        sys.path[:0] = [str(core_folder), str(REPO)]
        os.chdir(core_folder)
        module = core_folder / "modules" / "standin"  # the core refuses to start without a module
        module.mkdir()
        (module / "__init__.py").write_text("", encoding="utf-8")
        (module / "interface.py").write_text(
            "from utils.models import *\n"
            "module_information = ModuleInformation(service_name='Standin', module_supported_modes=ModuleModes.download,\n"
            "                                       flags=ModuleFlags.hidden, netlocation_constant='standin')\n"
            "class ModuleInterface:\n"
            "    def __init__(self, controller):\n"
            "        self.options = controller.orpheus_options\n",
            encoding="utf-8",
        )
        self.tree = ast.parse((REPO / "gui.py").read_text(encoding="utf-8"))
        self.names = {
            "os": os, "sys": sys, "json": json, "copy": copy, "platform": platform, "logging": logging, "traceback": traceback,
            "tkinter": types.SimpleNamespace(Variable=Variable, StringVar=StringVar, BooleanVar=BooleanVar),
            "current_settings": {}, "settings_vars": {"globals": {}, "credentials": {}}, "orpheus_instance": None,
            "CONFIG_FILE_PATH": str(self.settings_file), "CONFIG_FILE_NAME": "settings.json",
            "_DATA_DIR": str(core_folder), "_SCRIPT_DIR": str(core_folder), "_AMAZON_MUSIC_HIDDEN_CRED_KEYS": (),
            "find_system_ffmpeg": lambda: (False, None), "_repair_ffmpeg_path_in_settings": lambda *_a, **_k: None,
            "show_centered_messagebox": self._no_message, "initialize_orpheus": lambda: None,
            "gui_settings": None, "search_result_data": None,
        }
        self.run([n for n in self.tree.body
                  if isinstance(n, ast.FunctionDef) and n.name in _FUNCTIONS
                  or isinstance(n, ast.Assign) and getattr(n.targets[0], "id", "") in _CONSTANTS])
        self.run([next(n for n in ast.walk(self.tree)
                       if isinstance(n, ast.Assign) and getattr(n.targets[0], "id", "") == "DEFAULT_SETTINGS"
                       and isinstance(n.value, ast.Dict) and len(n.value.keys) >= 2)])
        run_download = next(n for n in self.tree.body if isinstance(n, ast.FunctionDef) and n.name == "run_download_in_thread")
        self._merge = self._statements(run_download, "section_key", "parsed_url")

    @staticmethod
    def _statements(function, first, end):
        """From the loop over ``first`` up to (not including) the line that sets ``end``."""
        def sets(node, name):
            return isinstance(node, ast.Assign) and getattr(node.targets[0], "id", "") == name

        for block in ast.walk(function):
            body = getattr(block, "body", None)
            for i, node in enumerate(body if isinstance(body, list) else []):
                if isinstance(node, ast.For) and getattr(node.target, "id", "") == first:
                    return body[i:next(j for j in range(i, len(body)) if sets(body[j], end))]
        raise AssertionError(f"no loop over {first} in {function.name}")

    @staticmethod
    def _no_message(title, message, *_args, **_kwargs):
        raise AssertionError(f"{title}: {message}")

    def run(self, nodes):
        exec(compile(ast.Module(body=nodes, type_ignores=[]), "gui.py", "exec"), self.names)

    @property
    def defaults(self):
        return self.names["DEFAULT_SETTINGS"]["globals"]

    @property
    def shown(self):
        """What the app shows in its settings."""
        return self.names["current_settings"]["globals"]

    def stored(self):
        return json.loads(self.settings_file.read_text(encoding="utf-8"))["global"]

    def load(self):
        """The app starts: nothing left in memory, settings.json is read."""
        self.names["current_settings"] = {}
        self.names["load_settings"]()

    def downloader_settings(self, stored):
        """What a download gets: the settings the core has read, merged like in run_download_in_thread."""
        self.names.update(fresh_global_settings=stored, downloader_settings={},
                          all_section_keys=set(stored) | set(self.defaults))
        self.run(self._merge)
        return self.names["downloader_settings"]

    def save(self, changes=None):
        """The settings tab as gui.py builds it from the shown values, ``changes`` made in it, then saved.

        changes: {section: {key: value}}
        """
        wanted = {section: {**values, **(changes or {}).get(section, {})} for section, values in self.shown.items()}
        flags = wanted["advanced"]["conversion_flags"]
        fields = {
            "advanced.conversion_flags.aac.audio_bitrate": StringVar(flags["aac"]["audio_bitrate"]),
            "advanced.conversion_flags.flac.compression_level": StringVar(str(flags["flac"]["compression_level"])),
            "advanced.conversion_flags.mp3.setting": StringVar(flags["mp3"].get("audio_bitrate", "VBR -V0")),
            "advanced.conversion_flags.opus.b:a": StringVar(flags["opus"]["b:a"]),
        }
        for section, defaults in self.defaults.items():
            for key, default in defaults.items():
                name, value = f"{section}.{key}", wanted[section][key]
                if key == "conversion_flags":
                    continue
                if key == "disabled_search_platforms":  # its boxes change the shown settings at once
                    self.shown[section][key] = value
                    fields[name] = None
                elif key == "codec_conversions":
                    fields[name] = {f"{source}_{end}": StringVar(codec) for source, target in value.items()
                                    for end, codec in (("source", source), ("target", target))}
                else:
                    fields[name] = BooleanVar(bool(value)) if isinstance(default, bool) else StringVar(str(value))
        self.names["settings_vars"] = {"globals": fields, "credentials": {}}
        assert self.names["save_settings"](show_confirmation=False) is True
