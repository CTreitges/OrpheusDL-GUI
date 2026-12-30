"""Keep the app's settings in settings.json and hand them to the core where it looks for them.

At every start the core writes settings.json anew and leaves out every key it
does not know (``Orpheus.update_module_storage``). That hits settings only the
app has, such as "Minimize To Tray", and those the core has moved to another
section, such as the conversion settings: saved, but gone after a restart.

The core is not part of this repo, so gui.py calls :func:`keep_settings` before
it starts the core. The core then writes all of them itself: one write, no second
copy of a file that holds sign-ins.

The app keeps its settings under "advanced", where the core of release
v2.0.3-hires.17 (d8f339e) reads them too. The current core reads some of them
elsewhere (since OrpheusDL 1a914a1 and 4dbf612, August 2026) and fills those
places with its own defaults, so what the app has stored always leads:
:func:`add_conversion` for a download, :func:`keep_settings` in settings.json.
Only what the app has never stored is taken from there (:func:`take_over`).
"""

from __future__ import annotations

from hires.existing_files import SETTING, skip_existing

SUBSCRIPTION = "disable_subscription_checks"
#: "advanced" in the app, "codec_conversion" in the current core.
CONVERSION = (
    "codec_conversions", "conversion_flags", "conversion_keep_original", "ffmpeg_path", "enable_undesirable_conversions",
)
#: Where the current core looks for what the app keeps under "advanced".
CORE_PLACES = (("codec_conversion", CONVERSION), ("general", (SUBSCRIPTION,)))


def stored_globals(settings) -> dict:
    """The "global" part of what is in settings.json; empty if the file holds something else."""
    stored = settings.get("global") if isinstance(settings, dict) else None
    return stored if isinstance(stored, dict) else {}


def take_over(stored) -> None:
    """Fill what is missing under "advanced" from the places of the current core.

    Somebody who used that core without this app has the choice only there. The
    app's default would replace it: "keep original" off, and the original is gone.
    """
    advanced = stored.setdefault("advanced", {})
    for section, keys in CORE_PLACES:
        there = stored.get(section)
        if isinstance(there, dict) and isinstance(advanced, dict):
            for key in keys:
                if key in there:
                    advanced.setdefault(key, there[key])


def _copy_to_core_places(stored, known) -> None:
    """Store the app's values where this core looks, too.

    A start of the core without the app drops them under "advanced". :func:`take_over`
    would then find the core's defaults there: "keep original" off, and the original is gone.
    """
    advanced = stored["advanced"]
    for section, keys in CORE_PLACES:
        for key in keys:
            if isinstance(advanced, dict) and key in advanced and key in known.get(section, {}):
                place = stored.setdefault(section, {})
                if isinstance(place, dict):
                    # The core drops a value of another type than its default.
                    value = advanced[key]
                    place[key] = bool(value) if isinstance(known[section][key], bool) else value


def keep_settings(orpheus_class) -> None:
    """Let the core know every global setting that is stored. Safe to call again.

    "Ignore Existing Files" is switched on if nobody has chosen: a setting that
    gets lost must not cost music.
    """
    original = orpheus_class.update_module_storage
    if getattr(original, "_keeps_settings", False):
        return

    def update_module_storage(self, *args, **kwargs):
        stored = stored_globals(self.settings)
        known = self.default_global_settings
        take_over(stored)
        _copy_to_core_places(stored, known)
        for section, values in stored.items():
            if isinstance(values, dict):
                for key, value in values.items():
                    known.setdefault(section, {}).setdefault(key, value)
        known.setdefault("advanced", {})[SETTING] = skip_existing(stored)
        return original(self, *args, **kwargs)

    update_module_storage._keeps_settings = True
    orpheus_class.update_module_storage = update_module_storage


def add_conversion(downloader_settings) -> None:
    """Put the app's conversion settings also where the current core reads them.

    Without them it converts as in its own defaults and deletes the original.
    """
    advanced = downloader_settings["advanced"]
    downloader_settings.setdefault("codec_conversion", {}).update({key: advanced[key] for key in CONVERSION})
