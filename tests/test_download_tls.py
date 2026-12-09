"""File downloads in gui.py check the server certificate (security audit 2026-12-09, finding O-1).

``cancellable_download_file`` replaces the core's ``download_file`` at start and
fetched every audio file and cover with ``verify=False``. Whoever could redirect
the connection (open Wi-Fi, tampered router) could pose as the download server,
read the request headers and choose the bytes that were saved.

gui.py cannot be imported in a test (it builds a window), so the real
``patch_download_file_for_cancellation`` is executed from the syntax tree. It
patches a stand-in ``utils.utils`` with a real ``requests`` session and runs
against a real local HTTPS server with a self-made certificate.
"""

from __future__ import annotations

import ast
import glob
import http.server
import os
import ssl
import subprocess
import sys
import threading
import types

import pytest

requests = pytest.importorskip("requests")
pytest.importorskip("tqdm")

REPO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
GUI_PY = os.path.join(REPO, "gui.py")

BODY = b"bytes from the download server"
SECRET = "Bearer marker-0815"


class DownloadCancelledError(Exception):
    pass


@pytest.fixture
def download_file(monkeypatch):
    with open(GUI_PY, encoding="utf-8") as handle:
        tree = ast.parse(handle.read())
    patch = next(n for n in tree.body
                 if isinstance(n, ast.FunctionDef) and n.name == "patch_download_file_for_cancellation")

    utils_module = types.ModuleType("utils.utils")
    utils_module.download_file = lambda *a, **k: None
    utils_module.r_session = requests.Session()
    utils_module.silentremove = os.remove
    package = types.ModuleType("utils")
    package.utils = utils_module
    monkeypatch.setitem(sys.modules, "utils", package)
    monkeypatch.setitem(sys.modules, "utils.utils", utils_module)
    # Keep the real Downloader untouched: its patch fails to import and is skipped.
    monkeypatch.setitem(sys.modules, "orpheus.music_downloader", None)

    namespace = {"_download_cancelled": False, "DownloadCancelledError": DownloadCancelledError}
    exec(compile(ast.Module(body=[patch], type_ignores=[]), GUI_PY, "exec"), namespace)
    namespace["patch_download_file_for_cancellation"]()
    assert utils_module.download_file.__name__ == "cancellable_download_file"
    return utils_module.download_file


@pytest.fixture
def https_server(tmp_path, monkeypatch):
    """HTTPS server on 127.0.0.1 with a self-made certificate: (url, certificate file, what the server saw)."""
    key, cert = tmp_path / "key.pem", tmp_path / "cert.pem"
    try:
        subprocess.run(
            ["openssl", "req", "-x509", "-newkey", "rsa:2048", "-nodes", "-days", "1", "-subj", "/CN=127.0.0.1",
             "-addext", "subjectAltName=IP:127.0.0.1", "-keyout", str(key), "-out", str(cert)],
            check=True, capture_output=True,
        )
    except (OSError, subprocess.CalledProcessError) as exc:
        pytest.skip(f"openssl cannot make a test certificate here: {exc}")
    # The developer's own environment must not decide whom the download trusts.
    monkeypatch.delenv("REQUESTS_CA_BUNDLE", raising=False)
    monkeypatch.delenv("CURL_CA_BUNDLE", raising=False)
    seen = {"requests": 0, "authorization": None}

    class Handler(http.server.BaseHTTPRequestHandler):
        def do_GET(self):  # noqa: N802
            seen["requests"] += 1
            seen["authorization"] = self.headers.get("Authorization")
            self.send_response(200)
            self.send_header("Content-Length", str(len(BODY)))
            self.end_headers()
            self.wfile.write(BODY)

        def log_message(self, *_args):
            pass

    server = http.server.HTTPServer(("127.0.0.1", 0), Handler)
    context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    context.load_cert_chain(str(cert), str(key))
    server.socket = context.wrap_socket(server.socket, server_side=True)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        yield f"https://127.0.0.1:{server.server_address[1]}", str(cert), seen
    finally:
        server.shutdown()
        server.server_close()


def test_download_refuses_a_server_with_an_untrusted_certificate(https_server, download_file, tmp_path):
    url, _cert, seen = https_server
    target = tmp_path / "cover.jpg"

    with pytest.raises(requests.exceptions.SSLError):
        download_file(f"{url}/cover.jpg", str(target), headers={"Authorization": SECRET})

    assert not target.exists()
    # The handshake failed, so neither the request nor its headers ever left.
    assert seen == {"requests": 0, "authorization": None}


def test_download_still_works_when_the_certificate_is_trusted(https_server, download_file, tmp_path, monkeypatch):
    """Control: the same server is accepted once its certificate is a trusted one."""
    url, cert, seen = https_server
    monkeypatch.setenv("REQUESTS_CA_BUNDLE", cert)
    target = tmp_path / "cover.jpg"

    download_file(f"{url}/cover.jpg", str(target), headers={"Authorization": SECRET})

    assert target.read_bytes() == BODY
    assert seen == {"requests": 1, "authorization": SECRET}


# -- Guard: no place in the app's own code switches the certificate check off ----

OWN_SOURCES = sorted(
    [GUI_PY, os.path.join(REPO, "update_checker.py")]
    + glob.glob(os.path.join(REPO, "hires", "*.py"))
    + glob.glob(os.path.join(REPO, "installer", "*.py"))
)


def _macos_bundle_block(tree, source):
    """Line range of the ``if frozen and darwin`` block at the top of gui.py, or None."""
    for node in tree.body:
        if isinstance(node, ast.If):
            test = ast.get_source_segment(source, node.test) or ""
            if "frozen" in test and "darwin" in test:
                return node.lineno, node.end_lineno
    return None


def _certificate_check_switches(path):
    """Every place in ``path`` that turns the certificate check off, as "file:line what"."""
    with open(path, encoding="utf-8") as handle:
        source = handle.read()
    tree = ast.parse(source)
    # Known exception: the macOS bundle block in gui.py. Whether it stays is an open decision of its own
    # (finding O-2); it only runs in the built macOS app.
    skip = _macos_bundle_block(tree, source) if path == GUI_PY else None
    found = []
    for node in ast.walk(tree):
        what = None
        if isinstance(node, ast.keyword) and node.arg in ("verify", "ssl"):
            if isinstance(node.value, ast.Constant) and node.value.value is False:
                what = f"{node.arg}=False"
                node = node.value
        elif isinstance(node, ast.Attribute) and node.attr in ("_create_unverified_context", "CERT_NONE"):
            what = node.attr
        elif isinstance(node, ast.Assign) and isinstance(node.value, ast.Constant) and node.value.value is False:
            if any(isinstance(t, ast.Attribute) and t.attr == "check_hostname" for t in node.targets):
                what = "check_hostname = False"
        if what and not (skip and skip[0] <= node.lineno <= skip[1]):
            found.append(f"{os.path.relpath(path, REPO)}:{node.lineno} {what}")
    return found


def test_no_own_code_switches_the_certificate_check_off():
    found = [hit for path in OWN_SOURCES for hit in _certificate_check_switches(path)]

    assert found == []
