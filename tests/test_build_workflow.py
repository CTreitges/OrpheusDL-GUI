"""Guards on what the release build puts into the app.

Every third-party source is fixed (audit O-4, tests at the end); the core is
the deliberate exception and its commit is recorded in each package.
The SoundCloud module comes from our fork at a pinned commit until upstream
has the fix (Go+ previews saved as tracks, stale client id; see HIRES.md).
Switching back to an unpinned upstream clone must be a deliberate change, not
an accident -- these tests make it one.
"""

import os
import re

import real_app

REPO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
WORKFLOW = os.path.join(REPO, ".github", "workflows", "build-release.yml")


def _workflow():
    with open(WORKFLOW, encoding="utf-8") as handle:
        return handle.read()


def test_soundcloud_module_comes_from_the_pinned_fork():
    text = _workflow()
    assert "SOUNDCLOUD_REPO: https://github.com/CTreitges/orpheusdl-soundcloud" in text
    assert re.search(r"SOUNDCLOUD_REF: [0-9a-f]{40}\n", text), "fork must be pinned to a full commit"
    assert 'git -C modules/soundcloud checkout --quiet "$SOUNDCLOUD_REF"' in text


def test_build_fails_if_the_soundcloud_fix_is_missing():
    assert "grep -q \"if i.get('snipped'):\" modules/soundcloud/interface.py" in _workflow()


def test_upstream_soundcloud_is_not_cloned_as_well():
    assert "bascurtiz/orpheusdl-soundcloud" not in _workflow()


SCRIPT = os.path.join(REPO, "installer", "windows", "Update OrpheusDL.cmd")


def test_release_builds_bake_the_tag_as_version():
    """D1: the app learns its version from the tag; a bad one fails the build."""
    text = _workflow()
    assert 'if [[ "$GITHUB_REF" == refs/tags/* ]]; then version="$GITHUB_REF_NAME"; fi' in text
    assert "> app/hires/_build_version.py" in text
    assert r"^v[0-9]+\.[0-9]+\.[0-9]+-hires\.[0-9]+$" in text


def test_build_version_is_bundled():
    with open(os.path.join(REPO, "gui.spec"), encoding="utf-8") as handle:
        assert "'hires._build_version'" in handle.read()


def test_windows_zip_contains_the_update_script():
    assert 'cp "installer/windows/Update OrpheusDL.cmd" dist/' in _workflow()


def test_second_test_version_is_never_built_for_a_tag():
    """Review PR #3: on a tag the release job attaches artifacts/**/* -- a
    second ZIP with the same name and another baked version must not exist."""
    text = _workflow()
    guard = "inputs.second_version != '' && !startsWith(github.ref, 'refs/tags/')"
    for step in ("- name: Build second version", "- name: Upload second version"):
        block = text[text.index(step):]
        assert guard in block.split("\n      - name:")[0], step


def test_update_script_failure_text_claims_nothing():
    """Review PR #3: exit 1 can mean 'EXE updated, modules not' -- the console
    must not say that nothing was replaced; the message window tells."""
    with open(SCRIPT, encoding="utf-8") as handle:
        text = handle.read()
    assert "nothing was replaced" not in text.lower()
    assert "The message window said what happened" in text


def test_update_script_only_calls_the_new_exe():
    """One code path: the script hands everything to the EXE (--install-into)."""
    with open(SCRIPT, "rb") as handle:
        raw = handle.read()
    assert b"\r\n" in raw and b"\n" not in raw.replace(b"\r\n", b""), "cmd needs CRLF"
    text = raw.decode("ascii")
    assert 'start "" /wait "%~dp0OrpheusDL_GUI.exe" --install-into "%TARGET%" %*' in text
    assert 'set "TARGET=%~dp0.."' in text
    for word in ("copy ", "move ", "del ", "rmdir", "xcopy", "robocopy"):
        assert word not in text.lower(), f"the script must not touch files itself ({word.strip()})"


# -- Every third-party source of the release build is fixed (security audit O-4) --
#
# A module, package or action that is fetched "as it is today" lets whoever
# controls it (or takes it over) put code into the next release unseen. The core
# itself stays unpinned on purpose (#14); its resolved commit goes into the
# package instead, so a broken start can be traced to it.

CORE_COMMIT_FILE = "ORPHEUS_CORE_COMMIT.txt"
SHA = r"[0-9a-f]{40}"


#: Requirement files the build installs. The core's own requirements.txt moves with
#: the core (#14); every file of this repo must pin each line.
CORE_REQUIREMENTS = "requirements.txt"
PINNED_FILES = ("requirements-gui.txt", "build-constraints.txt")


def _pinned_file_lines(name):
    with open(os.path.join(REPO, name), encoding="utf-8") as handle:
        return [line.strip() for line in handle if line.strip() and not line.startswith("#")]


def _is_exact(spec):
    return re.fullmatch(r"[A-Za-z0-9_.\[\]-]+==[0-9][0-9A-Za-z.+-]*", spec) is not None


def _loose_sources(text):
    env = dict(re.findall(rf"^\s+([A-Z_]+_REF): ({SHA})\s*$", text, re.M))
    loose = []
    for match in re.finditer(r"git clone (?:--[\w-]+(?: \d+)? )*(?P<url>\S+)\s+(?P<dir>\S+)", text):
        directory = match.group("dir")
        if directory == "app" and match.group("url") == '"$ORPHEUS_REPO"':
            continue  # the core, unpinned by decision; its commit is recorded (test below)
        pinned = re.search(rf'git -C {re.escape(directory)} checkout --quiet "\$(\w+)"', text)
        if not (pinned and pinned.group(1) in env):
            loose.append(f"git clone {match.group('url')} -> {directory} (default branch)")
    for match in re.finditer(r"pip install ([^\n]*)", text):
        args = match.group(1).split()
        skip_next = False
        for position, arg in enumerate(args):
            if skip_next:
                skip_next = False
                continue
            if arg in ("-r", "-c"):
                skip_next = True
                listed = args[position + 1] if position + 1 < len(args) else ""
                if arg == "-r" and listed not in (CORE_REQUIREMENTS,) + PINNED_FILES:
                    loose.append(f"pip: -r {listed} (file not checked by this guard)")
                continue
            if arg == "--target":
                skip_next = True
                continue
            if arg.startswith("-"):
                continue
            arg = arg.strip("\"'")
            if arg.startswith("git+"):
                ref = re.search(r"@\$\{(\w+)\}$", arg)
                if not (re.search(rf"@{SHA}$", arg) or (ref and ref.group(1) in env)):
                    loose.append(f"pip: {arg} (no commit)")
            elif not _is_exact(arg):
                loose.append(f"pip: {arg} (no exact version)")
    for name in PINNED_FILES:
        loose += [f"{name}: {line} (no exact version)" for line in _pinned_file_lines(name) if not _is_exact(line)]
    for action in sorted(set(re.findall(r"uses: (\S+)", text))):
        if not re.search(rf"@{SHA}$", action):
            loose.append(f"action {action} (tag instead of commit)")
    return loose


def test_o1_release_build_legt_jede_fremdquelle_fest():
    """Release build: every module, package and action at a fixed commit or version (audit O-4)."""
    loose = _loose_sources(_workflow())

    assert not loose, "unpinned sources in the release build:\n  - " + "\n  - ".join(sorted(set(loose)))


def test_release_build_guard_sees_unpinned_sources():
    """The guard itself: a clone, a package and an action without a fixed state are reported."""
    text = (
        "    steps:\n"
        "      - uses: actions/checkout@v4\n"
        "      - run: |\n"
        "          git clone --depth 1 https://example.invalid/mod modules/mod\n"
        "          pip install pyinstaller\n"
        "          pip install six==1.*\n"
        "          pip install -r requirements-extra.txt\n"
        "          git clone https://example.invalid/fork app\n"
        '          pip install --target vendor/x "git+https://example.invalid/x"\n'
    )
    loose = _loose_sources(text)

    assert any("modules/mod" in item for item in loose)
    assert any("pyinstaller" in item for item in loose)
    assert any("git+https://example.invalid/x" in item for item in loose)
    assert any("actions/checkout@v4" in item for item in loose)
    assert any("six==1.*" in item for item in loose)
    assert any("requirements-extra.txt" in item for item in loose)
    assert any("example.invalid/fork" in item for item in loose)


def test_release_build_guard_wants_a_commit_not_a_branch_as_ref():
    text = (
        "env:\n"
        "  MOD_REF: main\n"
        "jobs:\n"
        "          git clone https://example.invalid/mod modules/mod\n"
        '          git -C modules/mod checkout --quiet "$MOD_REF"\n'
    )
    assert any("modules/mod" in item for item in _loose_sources(text))


def test_release_build_records_the_core_commit_in_every_package():
    text = _workflow()
    assert re.search(rf"git -C app rev-parse HEAD > app/{CORE_COMMIT_FILE}", text)
    assert f"cp {CORE_COMMIT_FILE} dist/" in text
    assert f"cp {CORE_COMMIT_FILE} dist-second/" in text


def test_release_build_writes_to_the_repo_only_in_the_release_job():
    text = _workflow()
    assert re.search(r"^permissions:\n  contents: read\n", text, re.M), "top level must be read-only"
    release = text[text.index("\n  release:\n"):]
    assert re.search(r"\n    permissions:\n      contents: write\n", release)
    assert text.count("contents: write") == 1


def test_release_build_checkout_keeps_no_token():
    text = _workflow()
    checkouts = len(re.findall(r"uses: actions/checkout@", text))
    assert checkouts and text.count("persist-credentials: false") == checkouts


def test_release_build_checks_the_built_app_refuses_untrusted_certificates():
    """Audit O-2: the macOS build (and Linux) runs the app's TLS self-test against an untrusted server."""
    text = _workflow()
    assert "Check the built app verifies certificates" in text
    step = text[text.index("Check the built app verifies certificates"):]
    step = step[:step.index("\n      - ")] if "\n      - " in step else step
    assert "if: matrix.label != 'windows'" in step, "must run on macOS"
    assert 'ORPHEUS_TLS_SELFTEST="https://127.0.0.1:8443/ https://' in step
    assert "OrpheusDL GUI.app/Contents/MacOS/OrpheusDL_GUI" in step


# -- A failed command must stop its step on every system --


def _steps_that_ignore_failures(text):
    """Multi-line steps that run on Windows in PowerShell, which goes on after a failed command."""
    loose = []
    build = text[text.index("\n  build:\n"):text.index("\n  release:\n")]
    for step in re.split(r"\n      - ", build)[1:]:
        script = re.search(r"\n        run: \|\n((?:          .*\n|\s*\n)*)", step + "\n")
        if not script:
            continue
        commands = [line for line in script.group(1).splitlines() if line.strip() and not line.strip().startswith("#")]
        never_on_windows = re.search(r"\n        if: matrix\.label (?:== '(?:linux|macos)'|!= 'windows')\n", step)
        if len(commands) > 1 and not never_on_windows and "\n        shell: bash\n" not in step:
            loose.append(step.splitlines()[0])
    return loose


def test_release_build_stops_at_the_first_failed_command_on_windows():
    """A failed pip install in the middle of a PowerShell block does not end the step."""
    assert _steps_that_ignore_failures(_workflow()) == []


def test_the_failure_guard_sees_a_powershell_block():
    text = (
        "\n  build:\n    steps:\n"
        "      - name: Loose\n        run: |\n          # note\n          pip install a\n          pip install b\n\n"
        "      - name: Bash\n        shell: bash\n        run: |\n          pip install a\n          pip install b\n\n"
        "      - name: Linux only\n        if: matrix.label == 'linux'\n        run: |\n          a\n          b\n\n"
        "      - name: One command\n        run: |\n          a\n"
        "\n  release:\n"
    )
    assert _steps_that_ignore_failures(text) == ["name: Loose"]


def test_release_test_job_installs_what_the_tests_would_skip_without():
    """Without tqdm the job skips the checks of the certificate handling in test_download_tls.py.

    Without the packages of the core it skips every test with the real core, as in test_existing_files.py.
    """
    text = _workflow()
    job = text[text.index("\n  test:\n"):text.index("\n  build:\n")]
    with open(os.path.join(REPO, "tests", "test_download_tls.py"), encoding="utf-8") as handle:
        needed = set(re.findall(r'importorskip\("(\w+)"\)', handle.read()))
    needed -= {"certifi"}  # comes with requests
    assert "tqdm" in needed
    needed |= {"pillow" if name == "PIL" else name for name in real_app.CORE_NEEDS}
    assert [name for name in sorted(needed) if not re.search(rf" {name}==[0-9]", job)] == []
    assert '\n          CORE_TESTS: "1"' in job, "a missing core has to be a failure there, not a skip"
