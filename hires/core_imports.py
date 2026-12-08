"""Check that the OrpheusDL core provides every name gui.py imports from it.

The release build clones the core's default branch (no pin). If upstream drops
or renames something gui.py imports, the app would die before its window opens
(as with insert_gamdl_sys_path in OrpheusDL ced62b5). Run in the assembled app
folder after the dependencies are installed, this makes the build fail instead:

    python -m hires.core_imports .

Imports inside ``try`` blocks whose handler names ImportError or
ModuleNotFoundError are optional and skipped; broad handlers do not count.
"""

from __future__ import annotations

import ast
import importlib
import sys
from pathlib import Path

CORE_PACKAGES = ("utils", "orpheus")
# Only a handler that names the import error makes an import optional; a broad
# "except Exception" around a block would hide a core change (a patch silently off).
_IMPORT_ERRORS = {"ImportError", "ModuleNotFoundError"}


def _catches_import_error(handler: ast.ExceptHandler) -> bool:
    if handler.type is None:
        return False
    types = handler.type.elts if isinstance(handler.type, ast.Tuple) else [handler.type]
    return any(isinstance(t, ast.Name) and t.id in _IMPORT_ERRORS for t in types)


def required_core_imports(gui_source: str, packages=CORE_PACKAGES) -> list[tuple[str, str]]:
    """(module, name) pairs gui.py imports from the core outside optional try blocks."""
    tree = ast.parse(gui_source)
    optional = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Try) and any(_catches_import_error(h) for h in node.handlers):
            for stmt in node.body:
                optional.update(id(n) for n in ast.walk(stmt))
    found = set()
    for node in ast.walk(tree):
        if (
            isinstance(node, ast.ImportFrom)
            and node.module
            and node.module.split(".")[0] in packages
            and id(node) not in optional
        ):
            found.update((node.module, alias.name) for alias in node.names if alias.name != "*")
    return sorted(found)


def missing_core_imports(app_dir: str | Path, packages=CORE_PACKAGES) -> list[str]:
    """Names gui.py needs that the core in app_dir does not provide."""
    app_dir = Path(app_dir).resolve()
    if str(app_dir) not in sys.path:
        sys.path.insert(0, str(app_dir))
    missing = []
    for module, name in required_core_imports((app_dir / "gui.py").read_text(encoding="utf-8"), packages):
        try:
            mod = importlib.import_module(module)
        except Exception as exc:  # the module itself is gone or broken
            missing.append(f"{module} ({type(exc).__name__}: {exc})")
            continue
        if not hasattr(mod, name):
            try:
                importlib.import_module(f"{module}.{name}")  # a submodule, not an attribute
            except Exception:
                missing.append(f"{module}.{name}")
    return missing


def main(argv: list[str]) -> int:
    app_dir = argv[1] if len(argv) > 1 else "."
    missing = missing_core_imports(app_dir)
    count = len(required_core_imports((Path(app_dir) / "gui.py").read_text(encoding="utf-8")))
    if missing:
        print("gui.py needs names the OrpheusDL core no longer provides:")
        for entry in missing:
            print(f"  - {entry}")
        return 1
    print(f"OrpheusDL core provides all {count} names gui.py imports")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))
