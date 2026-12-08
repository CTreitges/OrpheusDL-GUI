"""The release build uses the current OrpheusDL core, and gui.py starts with it.

OrpheusDL ced62b5 (2026-08-17, "gamdl helpers removed") dropped
utils.vendor_bootstrap.insert_gamdl_sys_path. gui.py imported it at startup, so
the build pinned the core to d8f339e. The core is not part of this repo (the
build clones it), so these tests read gui.py and the workflow as text; the
start itself was checked against core b429eaf with the app assembled like the
build (PR description).
"""

from __future__ import annotations

import ast
import re
from pathlib import Path

REPO = Path(__file__).resolve().parents[1]
GUI_PY = REPO / "gui.py"
WORKFLOW = REPO / ".github" / "workflows" / "build-release.yml"

# What utils/vendor_bootstrap.py of the current core still defines.
CURRENT_VENDOR_BOOTSTRAP_API = {"bootstrap_vendor_paths"}


def _vendor_bootstrap_names_used_by_gui() -> set[str]:
    tree = ast.parse(GUI_PY.read_text(encoding="utf-8"))
    names = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.ImportFrom) and node.module == "utils.vendor_bootstrap":
            names.update(alias.name for alias in node.names)
    return names


def test_gui_imports_only_what_the_current_core_provides():
    used = _vendor_bootstrap_names_used_by_gui()
    assert used, "gui.py must still call bootstrap_vendor_paths"
    assert used <= CURRENT_VENDOR_BOOTSTRAP_API, f"not in the current core: {used - CURRENT_VENDOR_BOOTSTRAP_API}"


def test_gui_no_longer_calls_insert_gamdl_sys_path():
    assert "insert_gamdl_sys_path(" not in GUI_PY.read_text(encoding="utf-8")


def test_build_clones_the_core_without_a_pin():
    text = WORKFLOW.read_text(encoding="utf-8")
    assert "ORPHEUS_REF" not in text
    assert re.search(r'git clone --depth 1 "\$ORPHEUS_REPO" app\n', text)
    assert "def insert_gamdl_sys_path" not in text, "the gate for the old helper must go with the pin"


def test_build_logs_which_core_it_used():
    assert "git -C app log -1" in WORKFLOW.read_text(encoding="utf-8")
