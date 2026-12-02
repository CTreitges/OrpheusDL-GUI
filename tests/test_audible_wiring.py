"""Guards on how the Audible module (repo CTreitges/orpheusdl-audible) is wired into the app.

gui.py derives a platform's module folder from its name, lowercased without
spaces, and puts modules/ first on sys.path. A folder called "audible" would
hide the `audible` package the module (and Amazon Music) imports, so the
platform is "Audible Books" in folder modules/audiblebooks. These read the
sources instead of importing gui.py, like tests/test_default_settings.py.
"""

import ast
import os
import re
import sys

REPO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, REPO)
GUI_PY = os.path.join(REPO, "gui.py")
PLATFORM = "Audible Books"
MODULE = "audiblebooks"


def _read(*parts):
    with open(os.path.join(REPO, *parts), encoding="utf-8") as handle:
        return handle.read()


def _tree():
    return ast.parse(_read("gui.py"))


def _literal_dicts():
    for node in ast.walk(_tree()):
        if isinstance(node, ast.Dict):
            keys = [k.value if isinstance(k, ast.Constant) else None for k in node.keys]
            yield node, keys


def _string_map(node):
    return {
        k.value: v.value
        for k, v in zip(node.keys, node.values)
        if isinstance(k, ast.Constant) and isinstance(v, ast.Constant)
    }


def _module_dict(name):
    for node in _tree().body:
        if isinstance(node, ast.Assign) and any(isinstance(t, ast.Name) and t.id == name for t in node.targets):
            return _string_map(node.value)
    raise AssertionError(f"gui.py has no module-level {name}")


def test_folder_name_follows_the_gui_rule_and_does_not_hide_the_lib():
    assert PLATFORM.lower().replace(" ", "") == MODULE
    assert MODULE != "audible"


def test_default_credentials_make_the_platform_detectable():
    blocks = [node for node, keys in _literal_dicts()
              if PLATFORM in keys and "YouTube" in keys and isinstance(node.values[keys.index("YouTube")], ast.Dict)]
    assert blocks, "no default credentials block lists Audible Books"
    for block in blocks:
        value = block.values[[k.value for k in block.keys].index(PLATFORM)]
        assert _string_map(value) == {
            "locale": "de", "auth_file": "./config/audible-auth.json", "mp3_bitrate": "128k",
            "output_format": "mp3",
        }


def test_display_name_and_colour():
    assert _module_dict("SERVICE_DISPLAY_NAMES")[MODULE] == PLATFORM
    assert re.fullmatch(r"#[0-9A-Fa-f]{6}", _module_dict("SERVICE_COLORS")[MODULE])


def test_every_explicit_platform_map_knows_audible():
    to_orpheus = [_string_map(n) for n, keys in _literal_dicts() if "YouTube" in keys and "Spotify" in keys
                  and _string_map(n).get("YouTube") == "youtube"]
    from_orpheus = [_string_map(n) for n, keys in _literal_dicts() if _string_map(n).get("youtube") == "YouTube"
                    and "spotify" in keys]
    assert len(to_orpheus) >= 2 and len(from_orpheus) >= 1
    for mapping in to_orpheus:
        assert mapping.get(PLATFORM) == MODULE
    for mapping in from_orpheus:
        assert mapping.get(MODULE) == PLATFORM


def _function(name):
    return next(n for n in _tree().body if isinstance(n, ast.FunctionDef) and n.name == name)


def _optional_lists(func):
    return [
        [e.value for e in node.value.elts]
        for node in ast.walk(func)
        if isinstance(node, ast.Assign) and isinstance(node.value, ast.List)
        and any(isinstance(t, ast.Name) and t.id == "platforms_with_optional_credentials" for t in node.targets)
    ]


def test_platform_is_in_the_dropdown_before_login():
    lists = _optional_lists(_tree())
    assert any(PLATFORM in values for values in lists)


def test_search_all_only_includes_audible_once_signed_in():
    """Regression (review): "All" searched Audible for everyone and popped the Amazon login."""
    func = _function("get_searchable_platforms")
    (values,) = _optional_lists(func)
    assert PLATFORM not in values
    calls = [n for n in ast.walk(func) if isinstance(n, ast.Call) and getattr(n.func, "id", None) == "_audible_has_auth_file"]
    assert calls


def _auth_helper():
    namespace = {"os": os}
    exec(compile(ast.Module(body=[_function("_audible_has_auth_file")], type_ignores=[]), GUI_PY, "exec"), namespace)
    return namespace["_audible_has_auth_file"]


def test_auth_file_check_resolves_like_the_module(tmp_path):
    has_auth = _auth_helper()
    app = str(tmp_path)
    (tmp_path / "config").mkdir()
    assert has_auth({}, app) is False
    (tmp_path / "config" / "audible-auth.json").write_text("{}")
    assert has_auth({}, app) is True  # default ./config/audible-auth.json
    custom = {"credentials": {PLATFORM: {"auth_file": "mine.json"}}}
    assert has_auth(custom, app) is False
    (tmp_path / "config" / "mine.json").write_text("{}")
    assert has_auth(custom, app) is True  # bare names live in config/, like the module
    absolute = {"credentials": {PLATFORM: {"auth_file": str(tmp_path / "abs.json")}}}
    assert has_auth(absolute, app) is False


def test_audible_search_offers_authors_and_books():
    """Christof: search by title, author etc. The module answers "artist" (authors) and "album" (books)."""
    func = _function("update_search_types")
    for node in ast.walk(func):
        if isinstance(node, ast.Dict):
            keys = [k.value for k in node.keys if isinstance(k, ast.Constant)]
            if "youtube" in keys:
                value = node.values[keys.index("audible books")]
                assert [e.value for e in value.elts] == ["artist", "album"]
                return
    raise AssertionError("platform_types not found")


def test_switching_to_audible_selects_the_book_search():
    """Regression (review): with "artist" listed first, a switch from "track" landed on the author search."""
    namespace = {}
    exec(compile(ast.Module(body=[_function("_default_search_type")], type_ignores=[]), GUI_PY, "exec"), namespace)
    pick = namespace["_default_search_type"]
    assert pick(["artist", "album"]) == "album"
    assert pick(["track", "album", "artist"]) == "track"
    assert pick(["playlist", "channel"]) == "playlist"
    assert pick([]) == ""
    func = _function("update_search_types")
    assert any(isinstance(n, ast.Call) and getattr(n.func, "id", None) == "_default_search_type"
               for n in ast.walk(func))


def test_output_format_is_a_dropdown_with_help():
    """Christof: choose the format, with a "?" that explains the difference on hover."""
    # The "?" comes from the generic _hires_help(label, f"credentials.{platform_name}.{key}") on every
    # credential label (checked in test_help_coverage.py); it shows once HELP has the key.
    func = _function("_create_credential_tab_content")
    options = [
        [e.value for e in n.value.elts] for n in ast.walk(func)
        if isinstance(n, ast.Assign) and isinstance(n.value, ast.List)
        and any(isinstance(t, ast.Name) and t.id == "format_options" for t in n.targets)
    ]
    assert options == [["mp3", "m4b"]]
    combos = [
        n for n in ast.walk(func)
        if isinstance(n, ast.Call) and getattr(n.func, "attr", None) == "CTkComboBox"
        and any(kw.arg == "values" and getattr(kw.value, "id", None) == "format_options" for kw in n.keywords)
    ]
    assert len(combos) == 1, "no mp3/m4b dropdown in the credential tab"
    from hires.help_texts import HELP
    entry = HELP["credentials.Audible Books.output_format"]
    assert "mp3:" in entry.text and "m4b:" in entry.text and ".m4a" in entry.text and entry.recommendation


def test_login_dialog_is_registered_for_the_module():
    calls = [
        node for node in ast.walk(_tree())
        if isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute)
        and node.func.attr == "register_gui_handler"
        and node.args and isinstance(node.args[0], ast.Constant) and node.args[0].value == "audible_oauth_flow"
    ]
    assert len(calls) == 1


def test_login_dialog_title_is_not_fixed_to_amazon_music():
    source = _read("gui.py")
    assert "Amazon Music — browser login" not in source
    func = next(n for n in _tree().body if isinstance(n, ast.FunctionDef) and n.name == "_show_amazonmusic_oauth_dialog")
    assert "service_name" in [a.arg for a in func.args.args]


def _audible_url_helpers(name="audible_book_url"):
    wanted = {"AUDIBLE_STORE_DOMAINS", "audible_book_url", "audible_author_url"}
    picked = [
        node for node in _tree().body
        if (isinstance(node, ast.FunctionDef) and node.name in wanted)
        or (isinstance(node, ast.Assign) and any(isinstance(t, ast.Name) and t.id in wanted for t in node.targets))
    ]
    from urllib.parse import quote
    namespace = {"quote": quote}
    exec(compile(ast.Module(body=picked, type_ignores=[]), GUI_PY, "exec"), namespace)
    return namespace[name]


def test_author_hits_link_to_the_authors_books_in_the_library():
    """Author ids are an ASIN or "name:<name>"; the module reads them back from ?author=."""
    from urllib.parse import parse_qs, urlparse
    url = _audible_url_helpers("audible_author_url")
    assert url("B000APZOQA", "de") == "https://www.audible.de/library/titles?author=B000APZOQA"
    link = url("name:Jane & Doe", "uk")
    assert link.startswith("https://www.audible.co.uk/library/titles?author=")
    assert parse_qs(urlparse(link).query)["author"] == ["name:Jane & Doe"]
    func = _function("build_url_from_result")
    assert any(isinstance(n, ast.Call) and getattr(n.func, "id", None) == "audible_author_url"
               for n in ast.walk(func)), "artist hits must use the author link"


def test_search_result_becomes_a_book_link_the_module_parses():
    """Regression (review): search hits had no URL, so download and "open in browser" failed."""
    url = _audible_url_helpers()
    assert url("B004V0JJZS", "de") == "https://www.audible.de/pd/B004V0JJZS"
    assert url("B004V0JJZS", " uk ") == "https://www.audible.co.uk/pd/B004V0JJZS"
    assert url("B004V0JJZS", "us") == "https://www.audible.com/pd/B004V0JJZS"
    assert url("B004V0JJZS", "") == "https://www.audible.de/pd/B004V0JJZS"
    assert url("B004V0JJZS", "xx") == "https://www.audible.de/pd/B004V0JJZS"
    assert url("B004V0JJZS", "br") == "https://www.audible.com.br/pd/B004V0JJZS"
    # Books listed under an author carry the module's "@list" marker; the link is the plain book.
    assert url("B004V0JJZS@list", "de") == "https://www.audible.de/pd/B004V0JJZS"


def test_chapter_rows_link_to_their_chapter():
    """Regression (review): chapter ids "ASIN:index" became /pd/ASIN:3, which the module rejected."""
    url = _audible_url_helpers()
    assert url("B004V0JJZS", "de", chapter="3") == "https://www.audible.de/pd/B004V0JJZS?chapter=3"
    func = _function("build_url_from_result")
    assert any(isinstance(n, ast.Call) and getattr(n.func, "attr", None) == "partition"
               for n in ast.walk(func)), "build_url_from_result must split ASIN:index"


def test_url_builder_routes_audible_results():
    func = next(n for n in _tree().body if isinstance(n, ast.FunctionDef) and n.name == "build_url_from_result")
    calls = [n for n in ast.walk(func) if isinstance(n, ast.Call) and getattr(n.func, "id", None) == "audible_book_url"]
    compares = [n for n in ast.walk(func) if isinstance(n, ast.Compare)
                and any(isinstance(c, ast.Constant) and c.value == MODULE for c in n.comparators)]
    assert calls and compares


def test_release_build_clones_the_pinned_module():
    workflow = _read(".github", "workflows", "build-release.yml")
    assert "AUDIBLE_REPO: https://github.com/CTreitges/orpheusdl-audible" in workflow
    assert re.search(r"AUDIBLE_REF: [0-9a-f]{40}\n", workflow), "module must be pinned to a full commit"
    assert f'git clone "$AUDIBLE_REPO" modules/{MODULE}' in workflow
    assert f'git -C modules/{MODULE} checkout --quiet "$AUDIBLE_REF"' in workflow


def test_frozen_app_bundles_the_audible_package():
    spec = _read("gui.spec")
    assert 'collect_submodules("audible")' in spec
    assert "_audible_hiddenimports" in spec.split("hiddenimports=[", 1)[1]


def test_installer_lists_the_module():
    source = _read("installer", "build_installer.py")
    assert f'"{MODULE}"' in source.split("AVAILABLE_MODULES", 1)[1].split("]", 1)[0]
    assert f'"{MODULE}": "{PLATFORM}"' in source
