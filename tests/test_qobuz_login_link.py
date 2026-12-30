"""Only the real Qobuz login address opens by itself (gui.py, _maybe_auto_open_qobuz_auth_url).

It reads every log line, and titles and error texts of the services are in there too.
"""

import ast
import functools
import re
from pathlib import Path
from urllib.parse import urlparse

import pytest

GUI_PY = Path(__file__).resolve().parents[1] / "gui.py"
LOGIN = "https://auth.qobuz.com/oauth2/auth?client_id=1&state=abc"


@functools.lru_cache(maxsize=1)
def _code():
    tree = ast.parse(GUI_PY.read_text(encoding="utf-8"))
    function = next(n for n in tree.body if isinstance(n, ast.FunctionDef) and n.name == "_maybe_auto_open_qobuz_auth_url")
    return compile(ast.Module(body=[function], type_ignores=[]), str(GUI_PY), "exec")


@pytest.fixture
def opened():
    """Calls the real function with a line and returns what it opened."""
    urls = []
    names = {"re": re, "urlparse": urlparse, "_open_url": urls.append, "_last_auto_opened_qobuz_auth_url": None}
    exec(_code(), names)

    def call(line):
        names["_maybe_auto_open_qobuz_auth_url"](line)
        return urls

    return call


@pytest.mark.parametrize("url", [LOGIN, LOGIN.replace("auth.qobuz.com", "Auth.Qobuz.com")])
def test_the_real_address_opens_once(opened, url):
    opened(f"Qobuz browser login: {url}\n")
    assert opened(f"Qobuz browser login: ({url}).\n") == [url]


@pytest.mark.parametrize("url", [
    "https://evil.example/?auth.qobuz.com",
    "https://evil.example/auth.qobuz.com/oauth2/auth",
    "https://auth.qobuz.com.evil.example/oauth2/auth",
    "https://login.auth.qobuz.com/oauth2/auth",
    "https://evilauth.qobuz.com/oauth2/auth",
    "https://auth.qobuz.com@evil.example/oauth2/auth",
    "https://evil.example\\@auth.qobuz.com/oauth2/auth",
    "https://auth.qobuz.com\\.evil.example/oauth2/auth",
    "https://auth.qobuz.com:8443/oauth2/auth",
    "http://auth.qobuz.com/oauth2/auth",
    "https://[auth.qobuz.com/oauth2/auth",
])
def test_no_other_address_opens(opened, url):
    assert opened(f"Qobuz browser login: {url}\n") == []
