"""Check that the OrpheusDL core provides every name gui.py imports from it.

The release build clones the core's default branch (no pin). If upstream drops
or renames something gui.py imports, the app would die before its window opens
(as with insert_gamdl_sys_path in OrpheusDL ced62b5). Run in the assembled app
folder after the dependencies are installed, this makes the build fail instead:

    python -m hires.core_imports .

An import is optional only in a fallback ``try``: its body holds nothing but
imports and a handler catches the import error (or Exception), as gui.py does
for insert_gamdl_sys_path and utils.sleep. A ``try`` that also does work, like
the block that loads the core (it switches downloads off on ImportError), is
checked. ``import utils.x`` checks that the module exists.

It also checks the names hires/existing_files.py wraps: without them the app
would delete tracks before it has the new file. And it checks that the core
reads every setting of the app (hires/settings_check.py).
"""

from __future__ import annotations

import ast
import importlib
import sys
from pathlib import Path

CORE_PACKAGES = ("utils", "orpheus")
_IMPORT_ERRORS = {"ImportError", "ModuleNotFoundError", "Exception", "BaseException"}


def _catches_import_error(handler: ast.ExceptHandler) -> bool:
    if handler.type is None:
        return True
    types = handler.type.elts if isinstance(handler.type, ast.Tuple) else [handler.type]
    return any(isinstance(t, ast.Name) and t.id in _IMPORT_ERRORS for t in types)


def _is_import_fallback(node: ast.Try) -> bool:
    """try: <imports only> except ImportError: <fallback> -- an optional import."""
    return all(isinstance(stmt, (ast.Import, ast.ImportFrom)) for stmt in node.body) and any(
        _catches_import_error(h) for h in node.handlers
    )


def required_core_imports(gui_source: str, packages=CORE_PACKAGES) -> list[tuple[str, str]]:
    """(module, name) pairs gui.py imports from the core outside fallback try blocks.

    name is None for ``import utils.x``: only the module has to exist.
    """
    tree = ast.parse(gui_source)
    optional = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Try) and _is_import_fallback(node):
            for stmt in node.body:
                optional.update(id(n) for n in ast.walk(stmt))
    found = set()
    for node in ast.walk(tree):
        if id(node) in optional:
            continue
        if isinstance(node, ast.ImportFrom) and node.module and node.module.split(".")[0] in packages:
            found.update((node.module, alias.name) for alias in node.names if alias.name != "*")
        elif isinstance(node, ast.Import):
            found.update(
                (alias.name, None) for alias in node.names if alias.name.split(".")[0] in packages
            )
    return sorted(found, key=lambda pair: (pair[0], pair[1] or ""))


def missing_core_imports(app_dir: str | Path, packages=CORE_PACKAGES) -> list[str]:
    """Names gui.py needs that the core in app_dir does not provide."""
    app_dir = Path(app_dir).resolve()
    if str(app_dir) not in sys.path:
        sys.path.insert(0, str(app_dir))
    missing = []
    broken_modules = set()
    for module, name in required_core_imports((app_dir / "gui.py").read_text(encoding="utf-8"), packages):
        if module in broken_modules:
            continue
        try:
            mod = importlib.import_module(module)
        except Exception as exc:  # the module itself is gone or broken
            broken_modules.add(module)
            missing.append(f"{module} ({type(exc).__name__}: {exc})")
            continue
        if name is not None and not hasattr(mod, name):
            try:
                importlib.import_module(f"{module}.{name}")  # a submodule, not an attribute
            except Exception:
                missing.append(f"{module}.{name}")
    return missing


def missing_protection() -> list[str]:
    """Names hires/existing_files.py needs that the core does not have."""
    from hires.existing_files import missing_hooks

    try:
        core = importlib.import_module("orpheus.music_downloader")
        orpheus = importlib.import_module("orpheus.core").Orpheus
    except Exception as exc:
        return [f"orpheus ({type(exc).__name__}: {exc})"]
    missing = [f"orpheus.music_downloader: {name}" for name in missing_hooks(core)]
    if not hasattr(orpheus, "update_module_storage"):
        missing.append("orpheus.core: Orpheus.update_module_storage")
    return missing


def main(argv: list[str]) -> int:
    from hires.settings_check import unread_settings

    app_dir = argv[1] if len(argv) > 1 else "."
    missing = missing_core_imports(app_dir) + missing_protection()
    try:
        unread = unread_settings(app_dir)
    except (OSError, SyntaxError, ValueError) as exc:  # a file of the core is gone or broken
        unread = [f"no setting was checked ({type(exc).__name__}: {exc})"]
    count = len(required_core_imports((Path(app_dir) / "gui.py").read_text(encoding="utf-8")))
    for title, entries in (
        ("The app needs names the OrpheusDL core no longer provides:", missing),
        ("The app shows settings that would have no effect with this OrpheusDL core (hires/settings_check.py):", unread),
    ):
        if entries:
            print(title)
            for entry in entries:
                print(f"  - {entry}")
    if missing or unread:
        return 1
    print(f"OrpheusDL core provides all {count} names gui.py imports and reads all settings of the app")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))
