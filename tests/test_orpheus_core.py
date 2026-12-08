"""The release build uses the current OrpheusDL core, and gui.py starts with it.

OrpheusDL ced62b5 (2026-08-17, "gamdl helpers removed") dropped
utils.vendor_bootstrap.insert_gamdl_sys_path. gui.py imported it at startup, so
the build pinned the core to d8f339e. Now the build clones the core unpinned and
hires/core_imports.py fails the build when the core lacks a name gui.py needs.
The core is not part of this repo, so the gate is tested against a fake core in
tmp_path; the start itself was checked against core b429eaf (PR description).
"""

from __future__ import annotations

import re
import sys
import textwrap
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from hires import core_imports as ci  # noqa: E402

REPO = Path(__file__).resolve().parents[1]
GUI_PY = REPO / "gui.py"
WORKFLOW = REPO / ".github" / "workflows" / "build-release.yml"


def write(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(textwrap.dedent(text), encoding="utf-8")


def make_app(tmp_path: Path, gui_source: str, vendor_bootstrap: str) -> Path:
    """App folder like the build assembles it: core files plus gui.py on top."""
    app = tmp_path / "app"
    pkg = f"fakecore_{abs(hash(str(tmp_path)))}"  # unique package, no clash with other tests
    write(app / pkg / "__init__.py", "")
    write(app / pkg / "vendor_bootstrap.py", vendor_bootstrap)
    write(app / "gui.py", gui_source.replace("utils.", f"{pkg}."))
    return app, pkg


class TestRequiredImports:
    def test_real_gui_needs_bootstrap_vendor_paths(self):
        pairs = ci.required_core_imports(GUI_PY.read_text(encoding="utf-8"))
        assert ("utils.vendor_bootstrap", "bootstrap_vendor_paths") in pairs

    def test_real_gui_does_not_require_the_removed_helper(self):
        """insert_gamdl_sys_path is gone from the current core: gui.py may only try it."""
        pairs = ci.required_core_imports(GUI_PY.read_text(encoding="utf-8"))
        assert ("utils.vendor_bootstrap", "insert_gamdl_sys_path") not in pairs

    def test_import_inside_try_import_error_is_optional(self):
        src = "try:\n    from utils.x import a\nexcept ImportError:\n    a = None\nfrom utils.y import b\n"
        assert ci.required_core_imports(src) == [("utils.y", "b")]

    def test_try_that_does_not_catch_import_errors_still_counts(self):
        src = "try:\n    from utils.x import a\nexcept KeyError:\n    pass\n"
        assert ci.required_core_imports(src) == [("utils.x", "a")]

    def test_try_that_also_does_work_is_checked(self):
        """Delta review PR #14: gui.py's core-loading try switches downloads off on ImportError."""
        src = "try:\n    from orpheus.core import Orpheus\n    AVAILABLE = True\nexcept ImportError:\n    AVAILABLE = False\n"
        assert ci.required_core_imports(src) == [("orpheus.core", "Orpheus")]

    def test_import_only_try_with_broad_handler_is_a_fallback(self):
        src = "try:\n    from utils.sleep import keep_awake\nexcept Exception:\n    keep_awake = None\n"
        assert ci.required_core_imports(src) == []

    def test_plain_import_requires_the_module(self):
        src = "import utils.utils as utils_module\nimport os\n"
        assert ci.required_core_imports(src) == [("utils.utils", None)]

    def test_real_gui_requires_the_names_of_its_core_loading_block(self):
        pairs = ci.required_core_imports(GUI_PY.read_text(encoding="utf-8"))
        assert ("orpheus.music_downloader", "beauty_format_seconds") in pairs
        assert ("orpheus.core", "MediaIdentification") in pairs

    def test_nested_imports_in_functions_count_and_other_packages_do_not(self):
        src = "import os\nfrom hires import y\ndef f():\n    from orpheus.core import Z\n"
        assert ci.required_core_imports(src) == [("orpheus.core", "Z")]


class TestGateAgainstACore:
    GUI = "from utils.vendor_bootstrap import bootstrap_vendor_paths, insert_gamdl_sys_path\n"

    def test_old_gui_against_current_core_fails(self, tmp_path):
        app, pkg = make_app(tmp_path, self.GUI, "def bootstrap_vendor_paths():\n    return []\n")
        assert ci.missing_core_imports(app, (pkg,)) == [f"{pkg}.vendor_bootstrap.insert_gamdl_sys_path"]

    def test_gui_against_a_core_with_all_names_passes(self, tmp_path):
        core = "def bootstrap_vendor_paths():\n    return []\ndef insert_gamdl_sys_path(p):\n    return None\n"
        app, pkg = make_app(tmp_path, self.GUI, core)
        assert ci.missing_core_imports(app, (pkg,)) == []

    def test_name_gone_from_a_working_try_block_fails(self, tmp_path):
        gui = (
            "try:\n    from utils.vendor_bootstrap import bootstrap_vendor_paths, gone\n"
            "    READY = True\nexcept ImportError:\n    READY = False\n"
        )
        app, pkg = make_app(tmp_path, gui, "def bootstrap_vendor_paths():\n    return []\n")
        assert ci.missing_core_imports(app, (pkg,)) == [f"{pkg}.vendor_bootstrap.gone"]

    def test_missing_module_is_reported_once(self, tmp_path):
        app, pkg = make_app(tmp_path, "from utils.gone import a, b\nimport utils.gone\n", "")
        missing = ci.missing_core_imports(app, (pkg,))
        assert len(missing) == 1 and missing[0].startswith(f"{pkg}.gone (ModuleNotFoundError")


class TestBuildWorkflow:
    def test_build_clones_the_core_without_a_pin(self):
        text = WORKFLOW.read_text(encoding="utf-8")
        assert "ORPHEUS_REF" not in text
        assert re.search(r'git clone --depth 1 "\$ORPHEUS_REPO" app\n', text)
        assert "def insert_gamdl_sys_path" not in text, "the gate for the old helper must go with the pin"

    def test_build_logs_which_core_it_used(self):
        assert "git -C app log -1" in WORKFLOW.read_text(encoding="utf-8")

    def test_build_runs_the_import_gate_before_pyinstaller(self):
        text = WORKFLOW.read_text(encoding="utf-8")
        gate = text.find("python -m hires.core_imports .")
        deps = text.find("pip install -r requirements-gui.txt")
        build = text.find("pyinstaller gui.spec")
        assert 0 <= deps < gate < build
