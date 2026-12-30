"""Put the playlist sync protection into a fresh clone of the OrpheusDL core.

    python patches/apply.py <core folder>          put it in
    python patches/apply.py --test <core folder>   run its tests in the patched core

The release build does both with the core's latest state (the core is not pinned,
#14). If the protection does not fit or does not work there, this ends with an
error that says why, so no app is built without it. See README.md.
"""

from __future__ import annotations

import os
import re
import subprocess
import sys
from pathlib import Path

PATCH = Path(__file__).resolve().with_name("core-playlist-sync.patch")
#: The core commit the patch was made for.
MADE_FOR = "b429eaf34bf6526e9e6ea97defbab705b495e622"
COMMIT_FILE = "ORPHEUS_CORE_COMMIT.txt"
TESTS = "tests/test_playlist_sync.py"
#: How many tests the patch brings. Fewer means that some did not run.
TEST_COUNT = 74


class PatchError(Exception):
    pass


def _git(core: Path, *args: str) -> subprocess.CompletedProcess:
    return subprocess.run(
        ["git", "-C", str(core), *args], capture_output=True, text=True, encoding="utf-8", errors="replace"
    )


def apply(core: Path) -> str:
    """Patch ``core`` and return its commit. Raises PatchError with the reason."""
    top = _git(core, "rev-parse", "--show-toplevel")
    if top.returncode or Path(top.stdout.strip()).resolve() != core.resolve():
        # In a subfolder git apply skips every file and still reports success.
        raise PatchError(f"{core} is not the top folder of a clone of the core")
    commit = _git(core, "rev-parse", "HEAD").stdout.strip()

    result = _git(core, "apply", str(PATCH))
    if result.returncode:
        raise PatchError(
            f"The playlist sync patch does not fit core commit {commit} (made for {MADE_FOR}). "
            "The core changed in these places or now has its own version of the change. "
            f"Adapt patches/{PATCH.name}, see patches/README.md. git says: "
            + " | ".join(result.stderr.split("\n")).strip(" |")
        )

    with open(core / COMMIT_FILE, "a", encoding="utf-8", newline="\n") as handle:
        handle.write(f"patched with patches/{PATCH.name}\n")
    return commit


def run_tests(core: Path) -> None:
    """Run the patch's tests in the patched core. Raises PatchError unless every one passed.

    A conftest.py or pytest settings in the core could skip tests and still end
    with success, so neither is read and the number of passed tests has to match.
    --confcutdir keeps pytest out of the folders above the core: in the temp
    folder one that vanishes meanwhile ends the run.
    """
    env = {name: value for name, value in os.environ.items() if name != "PYTEST_ADDOPTS"}
    env["PYTEST_DISABLE_PLUGIN_AUTOLOAD"] = "1"
    result = subprocess.run(
        [
            sys.executable, "-m", "pytest", "-q", "-p", "no:cacheprovider", "--color=no", "--noconftest",
            "-c", str(PATCH.with_name("pytest.ini")), "--rootdir", ".", "--confcutdir", ".", TESTS,
        ],
        cwd=core, env=env, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
        text=True, encoding="utf-8", errors="replace",
    )
    print(result.stdout)
    summary = (result.stdout.strip().splitlines() or ["no output"])[-1]
    if result.returncode or not re.fullmatch(rf"{TEST_COUNT} passed(, \d+ warnings?)? in .*", summary):
        raise PatchError(
            f"The playlist sync protection does not work with this core: expected {TEST_COUNT} passed tests, "
            f"got: {summary}. See patches/README.md"
        )


def main(argv: list[str]) -> int:
    test = argv[1:2] == ["--test"]
    folders = argv[2:] if test else argv[1:]
    if len(folders) != 1:
        print(__doc__)
        return 2
    core = Path(folders[0])
    # The Windows console code page lacks characters git and pytest may print.
    sys.stdout.reconfigure(errors="replace")
    try:
        if test:
            run_tests(core)
        else:
            print(f"Playlist sync patch applied to core commit {apply(core)}")
    except PatchError as exc:
        print(f"::error title=Core patch::{exc}")
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))
