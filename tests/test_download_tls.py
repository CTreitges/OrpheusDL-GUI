"""File downloads in gui.py check the server certificate (security audit 2026-12-09, finding O-1).

``cancellable_download_file`` replaces the core's ``download_file`` at start and
fetched every audio file and cover with ``verify=False``. Whoever could redirect
the connection (open Wi-Fi, tampered router) could pose as the download server,
read the request headers and choose the bytes that were saved.

gui.py cannot be imported in a test (it builds a window), so the real
``patch_download_file_for_cancellation`` is executed from the syntax tree. It
patches a stand-in ``utils.utils`` whose ``requests`` session retries like the
core's, and runs against a real local HTTPS server with a self-made certificate.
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

REPO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
GUI_PY = os.path.join(REPO, "gui.py")

BODY = b"bytes from the download server"
SECRET = "Bearer marker-0815"


class DownloadCancelledError(Exception):
    pass


def _session_like_the_core():
    """``utils.create_requests_session()`` of the core, with fewer and shorter retries so a failure costs no minutes."""
    import requests
    from requests.adapters import HTTPAdapter
    from urllib3.util.retry import Retry

    session = requests.Session()
    retries = Retry(total=3, backoff_factor=0.1, status_forcelist=[429, 500, 502, 503, 504])
    session.mount("http://", HTTPAdapter(max_retries=retries))
    session.mount("https://", HTTPAdapter(max_retries=retries))
    return session


def _patched_download_file(monkeypatch, session):
    """Runs gui.py's real patch on a stand-in ``utils.utils`` with ``session`` and returns the patched function."""
    with open(GUI_PY, encoding="utf-8") as handle:
        tree = ast.parse(handle.read())
    patch = next(n for n in tree.body
                 if isinstance(n, ast.FunctionDef) and n.name == "patch_download_file_for_cancellation")

    utils_module = types.ModuleType("utils.utils")
    utils_module.download_file = lambda *a, **k: None
    utils_module.r_session = session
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
def session():
    pytest.importorskip("requests")
    return _session_like_the_core()


@pytest.fixture
def download_file(monkeypatch, session):
    pytest.importorskip("tqdm")
    return _patched_download_file(monkeypatch, session)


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
    # The developer's own environment must not decide whom the download trusts or which way it takes.
    monkeypatch.delenv("REQUESTS_CA_BUNDLE", raising=False)
    monkeypatch.delenv("CURL_CA_BUNDLE", raising=False)
    monkeypatch.setenv("NO_PROXY", "127.0.0.1")
    monkeypatch.setenv("no_proxy", "127.0.0.1")
    seen = {"connections": 0, "requests": 0, "authorization": None}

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

    class Server(http.server.HTTPServer):
        def get_request(self):
            seen["connections"] += 1  # counted before the handshake, so rejected attempts count too
            return super().get_request()

    server = Server(("127.0.0.1", 0), Handler)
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
    import requests

    url, _cert, seen = https_server
    target = tmp_path / "cover.jpg"

    with pytest.raises(requests.exceptions.SSLError):
        download_file(f"{url}/cover.jpg", str(target), headers={"Authorization": SECRET})

    assert not target.exists()
    # The handshake failed, so neither the request nor its headers ever left. One attempt only: a rejected
    # certificate is not retried, or the core's retry policy would hold every file for minutes.
    assert seen == {"connections": 1, "requests": 0, "authorization": None}


def test_download_still_works_when_the_certificate_is_trusted(https_server, download_file, tmp_path, monkeypatch):
    """Control: the same server is accepted once its certificate is a trusted one."""
    url, cert, seen = https_server
    monkeypatch.setenv("REQUESTS_CA_BUNDLE", cert)
    target = tmp_path / "cover.jpg"

    download_file(f"{url}/cover.jpg", str(target), headers={"Authorization": SECRET})

    assert target.read_bytes() == BODY
    assert seen == {"connections": 1, "requests": 1, "authorization": SECRET}


def test_a_refused_connection_is_still_retried(download_file, tmp_path, monkeypatch):
    """Control for the retry policy: only a rejected certificate fails at once."""
    import requests
    import socket

    with socket.socket() as probe:
        probe.bind(("127.0.0.1", 0))
        closed_port = probe.getsockname()[1]
    attempts = []
    real_connect = socket.socket.connect

    def counting_connect(sock, address):
        if address[1] == closed_port:  # other threads of the test run may connect elsewhere
            attempts.append(address)
        return real_connect(sock, address)

    monkeypatch.setenv("NO_PROXY", "127.0.0.1")
    monkeypatch.setenv("no_proxy", "127.0.0.1")
    monkeypatch.setattr(socket.socket, "connect", counting_connect)

    with pytest.raises(requests.exceptions.ConnectionError):
        download_file(f"https://127.0.0.1:{closed_port}/cover.jpg", str(tmp_path / "cover.jpg"))

    assert len(attempts) == 4  # the first try and the three retries of the session


def test_retry_policy_gives_up_on_a_rejected_certificate_only(download_file, session):
    """The policy itself, for the error kinds urllib3 hands it: 2.x names every rejection
    ``ssl.SSLCertVerificationError``, 1.x reports a certificate for the wrong host as ``CertificateError``."""
    import ssl

    from urllib3.exceptions import MaxRetryError, SSLError
    from urllib3.util.ssl_match_hostname import CertificateError

    policy = session.get_adapter("https://download.invalid/").max_retries

    for rejected in (ssl.SSLCertVerificationError("certificate verify failed"), CertificateError("hostname mismatch")):
        with pytest.raises(MaxRetryError):
            policy.increment("GET", "/cover.jpg", error=SSLError(rejected))
    # A broken handshake can pass; it is retried like before.
    assert policy.increment("GET", "/cover.jpg", error=SSLError(ssl.SSLEOFError("EOF occurred"))).total == 2


def test_download_patch_survives_a_session_it_cannot_adjust(monkeypatch):
    """If the retry policy cannot be changed, the checked download must still replace the core's unchecked one."""
    pytest.importorskip("tqdm")

    download_file = _patched_download_file(monkeypatch, types.SimpleNamespace(adapters=None))

    assert download_file.__name__ == "cancellable_download_file"


# -- Guard: no place in the app's own code switches the certificate check off ----

OWN_SOURCES = sorted(
    [GUI_PY, os.path.join(REPO, "update_checker.py")]
    + glob.glob(os.path.join(REPO, "hires", "*.py"))
    + glob.glob(os.path.join(REPO, "installer", "*.py"))
)


def _is_off(value):
    """A constant that switches a check off: False or 0, but not None (requests reads None as "the default")."""
    return isinstance(value, ast.Constant) and isinstance(value.value, (bool, int)) and not value.value


def _certificate_check_switches(path):
    """Every place in ``path`` that turns the certificate check off, as "file:line what"."""
    with open(path, encoding="utf-8") as handle:
        source = handle.read()
    tree = ast.parse(source)
    found = []
    for node in ast.walk(tree):
        what = None
        if isinstance(node, ast.keyword) and node.arg in ("verify", "ssl"):
            if _is_off(node.value):
                what = f"{node.arg}={node.value.value!r}"
                node = node.value
        elif isinstance(node, ast.Attribute) and node.attr in ("_create_unverified_context", "CERT_NONE"):
            what = node.attr
        elif isinstance(node, ast.Assign) and _is_off(node.value):
            # session.verify = False switches it off for every request of that session
            for target in node.targets:
                if isinstance(target, ast.Attribute) and target.attr in ("verify", "check_hostname"):
                    what = f"{target.attr} = {node.value.value!r}"
        if what:
            found.append(f"{os.path.relpath(path, REPO)}:{node.lineno} {what}")
    return found


def test_no_own_code_switches_the_certificate_check_off():
    found = [hit for path in OWN_SOURCES for hit in _certificate_check_switches(path)]

    assert found == []


# -- The built macOS app keeps the certificate check on (audit O-2) ---------------
#
# The head of gui.py runs before any other import. In the built macOS app it used to
# switch the check off for the whole process; now it points Python's OpenSSL at the
# certifi bundle inside the app. The head runs here unchanged in a process of its
# own, with the switches PyInstaller sets on a Mac.

HEAD_PROBE = r"""
import ast, os, sys
source = open(sys.argv[1], encoding="utf-8").read()
body = []
for node in ast.parse(source).body:
    if isinstance(node, ast.Import) and [a.name for a in node.names] == ["os"] and node.names[0].asname is None:
        break  # the head ends at the first plain "import os"
    body.append(node)
sys.frozen = True
sys.platform = "darwin"
exec(compile(ast.Module(body=body, type_ignores=[]), "gui.py(head)", "exec"), {"__name__": "head"})
sys.platform = "linux"
import certifi
print("SSL_CERT_FILE is certifi:", os.environ.get("SSL_CERT_FILE") == certifi.where())
import urllib.request
try:
    urllib.request.urlopen(sys.argv[2], timeout=5).read()
    print("urllib: ACCEPTED")
except Exception as exc:
    print("urllib: refused", type(exc).__name__)
"""


def _run_head(url, **env):
    full_env = {k: v for k, v in os.environ.items()
                if k not in ("SSL_CERT_FILE", "SSL_CERT_DIR", "ORPHEUS_TLS_SELFTEST")}
    full_env.update(env)
    return subprocess.run([sys.executable, "-c", HEAD_PROBE, GUI_PY, url], capture_output=True, text=True,
                          timeout=60, env=full_env, cwd=REPO)


def test_g2_macos_kopfblock_laesst_die_zertifikatspruefung_an(https_server):
    """The head of gui.py, as in the built macOS app, refuses a server nobody trusts."""
    pytest.importorskip("certifi")
    url, _cert, _seen = https_server
    result = _run_head(url + "/login")
    report = (result.stdout + result.stderr).strip()

    assert "urllib: refused" in report, report
    assert "ACCEPTED" not in report, report


def test_macos_head_points_ssl_at_the_bundled_certifi(https_server):
    pytest.importorskip("certifi")
    url, _cert, _seen = https_server
    report = _run_head(url).stdout

    assert "SSL_CERT_FILE is certifi: True" in report, report


def test_tls_selftest_needs_a_refusal_and_a_success(https_server):
    """The release-build probe: 0 only if the untrusted URL is refused and the trusted one reached."""
    url, cert, _seen = https_server
    port = url.rsplit(":", 1)[1]
    # Same server twice: by IP it matches its certificate, by name ("localhost") it does not.
    untrusted, trusted = f"https://localhost:{port}/", f"https://127.0.0.1:{port}/"
    probe = [sys.executable, "-c", "import sys; from hires import tls_selftest; sys.exit(tls_selftest.run(sys.argv[1]))"]
    env = {k: v for k, v in os.environ.items() if k not in ("SSL_CERT_FILE", "SSL_CERT_DIR")}

    trusting_the_test_cert = subprocess.run(probe + [f"{untrusted} {trusted}"], capture_output=True, text=True,
                                            timeout=60, cwd=REPO, env={**env, "SSL_CERT_FILE": cert})
    nothing_trusted = subprocess.run(probe + [f"{untrusted} {trusted}"], capture_output=True, text=True,
                                     timeout=60, cwd=REPO, env=env)
    swapped = subprocess.run(probe + [f"{trusted} {untrusted}"], capture_output=True, text=True,
                             timeout=60, cwd=REPO, env={**env, "SSL_CERT_FILE": cert})

    assert trusting_the_test_cert.returncode == 0, trusting_the_test_cert.stdout
    assert nothing_trusted.returncode == 1, nothing_trusted.stdout
    assert swapped.returncode == 1, swapped.stdout


def test_gui_runs_the_tls_selftest_before_anything_else():
    """The probe hook sits in the head, so the built app answers it without building a window."""
    with open(GUI_PY, encoding="utf-8") as handle:
        head = handle.read().split("\nimport os\n", 1)[0]
    assert "ORPHEUS_TLS_SELFTEST" in head
    assert "tls_selftest" in head
