"""Keep the app's settings in settings.json when the core starts.

At every start the core writes settings.json anew and leaves out every key it
does not know (``Orpheus.update_module_storage``). That hits settings only the
app has, such as "Minimize To Tray", and those the core has moved to another
section, such as the conversion settings: saved, but gone after a restart.

The core is not part of this repo, so gui.py calls :func:`keep_settings` before
it starts the core. The core then writes all of them itself: one write, no second
copy of a file that holds sign-ins.
"""

from __future__ import annotations

from hires.existing_files import SETTING, skip_existing


def stored_globals(settings) -> dict:
    """The "global" part of what is in settings.json; empty if the file holds something else."""
    stored = settings.get("global") if isinstance(settings, dict) else None
    return stored if isinstance(stored, dict) else {}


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
        for section, values in stored.items():
            if isinstance(values, dict):
                for key, value in values.items():
                    known.setdefault(section, {}).setdefault(key, value)
        known.setdefault("advanced", {})[SETTING] = skip_existing(stored)
        return original(self, *args, **kwargs)

    update_module_storage._keeps_settings = True
    orpheus_class.update_module_storage = update_module_storage
