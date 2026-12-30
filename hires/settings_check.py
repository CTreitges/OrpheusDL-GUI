"""Check that the core still reads every setting of the app, and where the app puts it.

The release build takes the newest core (no pin). In August 2026 that core moved
the conversion settings to a section of its own: the app went on showing them,
but they had no effect. hires/core_imports.py runs this check in the build, so
the next such move stops the build instead.

Both sources are only parsed, nothing is started. A setting is fine if the core
has a default for it in a place the app fills, and names it anywhere else in its
code. That it then does the right thing is for tests/test_core_settings.py.
"""

from __future__ import annotations

import ast
from pathlib import Path

from hires.core_settings import CONVERSION, SUBSCRIPTION

#: The core has other names for these (section "general").
CORE_NAMES = {"output_path": "download_path", "quality": "download_quality"}
#: Filled by hires/core_settings.py in addition to the section the app uses.
ALSO_FILLED = {**dict.fromkeys(CONVERSION, "codec_conversion"), SUBSCRIPTION: "general"}

_ONLY_THE_APP = "only the app itself reads it"
#: Setting: why the core does not have to read it.
EXCEPTIONS = {
    "codecs.include_dolby_atmos": "the current core reads it only with the quality 'atmos'; what to do with the switch is undecided",
    "general.output_path": "the app hands the folder to every download itself",
    "general.search_limit": _ONLY_THE_APP,
    "general.disabled_search_platforms": _ONLY_THE_APP,
    "general.play_sound_on_finish": _ONLY_THE_APP,
    "general.minimize_to_tray": _ONLY_THE_APP,
    "codecs.target_format": _ONLY_THE_APP,
    "codecs.target_keep_original": _ONLY_THE_APP,
    "advanced.hide_ffmpeg_warning": _ONLY_THE_APP,
    "advanced.check_for_updates": _ONLY_THE_APP,
    "advanced.ignore_existing_files": "hires/existing_files.py decides; core_imports checks what it wraps",
    "advanced.cover_variance_threshold": "has no effect, the released core did not read it either",
    "advanced.ignore_different_artists": "has no effect, the released core did not read it either",
}


def _entries(node: ast.Dict) -> dict[str, ast.expr]:
    return {key.value: value for key, value in zip(node.keys, node.values) if isinstance(key, ast.Constant)}


def _assigned_dict(tree: ast.AST, name: str) -> ast.Dict | None:
    """The filled dictionary assigned to ``name`` or ``self.name``."""
    for node in ast.walk(tree):
        if isinstance(node, ast.Assign) and isinstance(node.value, ast.Dict) and node.value.keys:
            if name in (getattr(node.targets[0], "id", None), getattr(node.targets[0], "attr", None)):
                return node.value
    return None


def _sections(node: ast.Dict) -> dict[str, set[str]]:
    return {section: set(_entries(value)) for section, value in _entries(node).items() if isinstance(value, ast.Dict)}


def _not_written_out(app: ast.Dict) -> list[str]:
    """Settings of the app this check cannot see: ``**other``, or a name where ``{...}`` should stand."""
    hidden = []
    for section, value in zip(app.keys, app.values):
        if not (isinstance(value, ast.Dict) and all(isinstance(key, ast.Constant) for key in (section, *value.keys))):
            name = section.value if isinstance(section, ast.Constant) else ast.unparse(section or value)
            hidden.append(f"{name}: not written out in gui.py, so not every setting in it was checked")
    return hidden


def _parse(path: Path) -> ast.AST:
    return ast.parse(path.read_text(encoding="utf-8"))


def unread_settings(app_dir: str | Path) -> list[str]:
    """One line per setting of gui.py that the core in ``app_dir`` would not read."""
    app_dir = Path(app_dir)
    app = _assigned_dict(_parse(app_dir / "gui.py"), "DEFAULT_SETTINGS")
    app = _entries(app).get("globals") if app else None
    if not isinstance(app, ast.Dict) or not app.keys:
        return ["gui.py: DEFAULT_SETTINGS with \"globals\" not found, so no setting was checked"]
    core_tree = _parse(app_dir / "orpheus" / "core.py")
    core = _assigned_dict(core_tree, "default_global_settings")
    if core is None:
        return ["orpheus/core.py: default_global_settings not found (hires/core_settings.py needs it too)"]

    places = _sections(core)
    in_defaults = {id(node) for node in ast.walk(core)}
    others = [_parse(path) for folder in ("orpheus", "utils") for path in sorted((app_dir / folder).glob("*.py"))
              if path.name != "core.py"]
    named = {node.value for tree in (core_tree, *others) for node in ast.walk(tree)
             if isinstance(node, ast.Constant) and isinstance(node.value, str) and id(node) not in in_defaults}

    wrong = _not_written_out(app)
    for section, keys in _sections(app).items():
        for key in sorted(keys):
            name = f"{section}.{key}"
            if name in EXCEPTIONS:
                continue
            core_key = CORE_NAMES.get(key, key) if section == "general" else key
            found = [place for place, known in places.items() if core_key in known]
            filled = {section, ALSO_FILLED.get(key, section)}
            if not found:
                wrong.append(f"{name}: the core has no such setting any more")
            elif not set(found) <= filled:
                wrong.append(f"{name}: the core looks under {', '.join(found)}, the app fills {', '.join(sorted(filled))}")
            elif core_key not in named:
                wrong.append(f"{name}: the core has a default for it but never reads it")
    return wrong
