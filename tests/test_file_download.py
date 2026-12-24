"""gui.py's download function saves a complete file or raises (hires/file_download.py).

It saved error answers as if they were the file, left half files behind and waited
forever for a silent server. The real ``patch_download_file_for_cancellation`` runs
from the syntax tree (gui.py cannot be imported, it builds a window) against a real
server on 127.0.0.1; every other address is refused.

The same through the real core: file_download_core_run.py, with the core of
test_existing_files.py or the checkout ORPHEUSDL_CORE names.
"""

from __future__ import annotations

import ast
import gzip
import http.server
import json
import os
import socket
import subprocess
import sys
import threading
import time
import types
from pathlib import Path

import pytest

requests = pytest.importorskip("requests")
pytest.importorskip("tqdm")

from requests.adapters import HTTPAdapter  # noqa: E402
from urllib3.util.retry import Retry  # noqa: E402

from test_existing_files import core_folder  # noqa: E402, F401 (a fixture)

REPO = Path(__file__).resolve().parents[1]
GUI_PY = REPO / "gui.py"
GOOD = bytes(range(256)) * 1200
OLD = b"the good file from before"
TOKEN = "secret-token-0815"


class DownloadCancelledError(Exception):
    pass


@pytest.fixture(autouse=True)
def only_this_machine(monkeypatch):
    real = socket.getaddrinfo

    def local_only(host, *args, **kwargs):
        assert host in ("127.0.0.1", "localhost"), f"real connection to {host}"
        return real(host, *args, **kwargs)

    monkeypatch.setattr(socket, "getaddrinfo", local_only)
    monkeypatch.setenv("NO_PROXY", "127.0.0.1")
    monkeypatch.setenv("no_proxy", "127.0.0.1")


@pytest.fixture
def server():
    """What it sends depends on the path; ``release`` ends the silent answers."""
    release = threading.Event()
    seen = []

    class Handler(http.server.BaseHTTPRequestHandler):
        def do_GET(self):  # noqa: N802
            kind = self.path.strip("/").split("?")[0]
            seen.append(kind)
            if kind == "silent":
                release.wait(20)
                return
            if kind.isdigit():
                body = b"<Error>AccessDenied</Error>"
                self.send_response(int(kind))
            elif kind == "busy":  # for six hours
                body = b"later"
                self.send_response(503)
                self.send_header("Retry-After", "21600")
            elif kind == "empty":
                body = b""
                self.send_response(200)
            else:
                body = gzip.compress(GOOD) if kind == "gzip" else GOOD
                self.send_response(200)
            if kind == "gzip":
                self.send_header("Content-Encoding", "gzip")
            if kind != "no_length":
                self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body[: len(body) // 2] if kind in ("cut", "stall") else body)
            if kind == "stall":
                self.wfile.flush()
                release.wait(20)

        def log_message(self, *_args):
            pass

    httpd = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    httpd.daemon_threads = True
    threading.Thread(target=httpd.serve_forever, args=(0.05,), daemon=True).start()
    yield types.SimpleNamespace(url=f"http://127.0.0.1:{httpd.server_port}", seen=seen)
    release.set()
    httpd.shutdown()
    httpd.server_close()


@pytest.fixture
def app(monkeypatch):
    """gui.py's download function on a session that retries like the core's, only with shorter pauses."""
    session = requests.Session()
    retries = Retry(total=3, backoff_factor=0.05, status_forcelist=[429, 500, 502, 503, 504])
    session.mount("http://", HTTPAdapter(max_retries=retries))
    module = types.ModuleType("utils.utils")
    module.download_file = lambda *a, **k: None
    module.r_session = session
    module.silentremove = os.remove
    package = types.ModuleType("utils")
    package.utils = module
    monkeypatch.setitem(sys.modules, "utils", package)
    monkeypatch.setitem(sys.modules, "utils.utils", module)
    monkeypatch.setitem(sys.modules, "orpheus.music_downloader", None)
    tree = ast.parse(GUI_PY.read_text(encoding="utf-8"))
    patch = next(n for n in tree.body
                 if isinstance(n, ast.FunctionDef) and n.name == "patch_download_file_for_cancellation")
    names = {"_download_cancelled": False, "DownloadCancelledError": DownloadCancelledError}
    exec(compile(ast.Module(body=[patch], type_ignores=[]), str(GUI_PY), "exec"), names)
    names["patch_download_file_for_cancellation"]()
    return types.SimpleNamespace(download=module.download_file, names=names, session=session)


@pytest.fixture
def short_limits(monkeypatch):
    """One second instead of a minute; the session gets it too, so old code cannot hang the test."""
    try:
        from hires import file_download
        monkeypatch.setattr(file_download, "STALL_TIMEOUT", 1)
    except ImportError:
        pass


def _in_thread(call):
    """(thread, outcome): a hanging download must fail the test, not stop it."""
    outcome = []

    def run():
        try:
            outcome.append(call())
        except BaseException as exc:
            outcome.append(exc)

    thread = threading.Thread(target=run, daemon=True)
    thread.start()
    return thread, outcome


@pytest.mark.parametrize("progress", [False, True])
@pytest.mark.parametrize("kind", ["good", "gzip", "no_length"])
def test_a_good_answer_is_saved_completely(app, server, tmp_path, kind, progress):
    target = tmp_path / "new folder" / "song.flac"

    assert app.download(f"{server.url}/{kind}", str(target), enable_progress_bar=progress) == str(target)

    assert target.read_bytes() == GOOD
    assert os.listdir(target.parent) == ["song.flac"]


def test_the_complete_file_replaces_the_old_one(app, server, tmp_path):
    target = tmp_path / "song.flac"
    target.write_bytes(OLD)

    app.download(f"{server.url}/good", str(target), skip_if_exists=False)

    assert target.read_bytes() == GOOD
    assert os.listdir(tmp_path) == ["song.flac"]


@pytest.mark.parametrize("existing", [False, True])
@pytest.mark.parametrize("kind", ["403", "404", "503", "206", "cut", "empty"])
def test_a_failed_download_leaves_nothing_and_keeps_the_old_file(app, server, tmp_path, kind, existing):
    target = tmp_path / "song.flac"
    if existing:
        target.write_bytes(OLD)

    with pytest.raises(requests.exceptions.RequestException) as error:
        app.download(f"{server.url}/{kind}?token={TOKEN}", str(target), skip_if_exists=False)

    assert os.listdir(tmp_path) == (["song.flac"] if existing else [])
    if existing:
        assert target.read_bytes() == OLD
    # The text goes into the failed list and error.txt.
    text = str(error.value)
    assert TOKEN not in text and "127.0.0.1" not in text
    if kind == "cut":
        assert "stopped before" in text or "incomplete" in text
    else:
        assert (f"status {kind}" if kind.isdigit() else "empty file") in text
    assert getattr(error.value, "response", None) is None  # it holds the address and the headers


def test_missing_bytes_are_noticed_even_if_the_library_says_nothing(app, tmp_path):
    """urllib3 1.x ends a short transfer without an error."""
    class Response:
        status_code = 200
        headers = {"content-length": "100"}

        def iter_content(self, chunk_size):
            yield b"x" * 40

        def close(self):
            pass

    sys.modules["utils.utils"].r_session = types.SimpleNamespace(get=lambda *a, **k: Response())

    with pytest.raises(requests.exceptions.RequestException, match="40 of 100"):
        app.download("http://127.0.0.1/x", str(tmp_path / "song.flac"))

    assert os.listdir(tmp_path) == []


@pytest.mark.parametrize("kind", ["silent", "stall"])
def test_a_silent_server_ends_the_download(app, server, tmp_path, short_limits, kind):
    started = time.monotonic()
    thread, outcome = _in_thread(
        lambda: app.download(f"{server.url}/{kind}?token={TOKEN}", str(tmp_path / "song.flac")))
    thread.join(8)

    assert not thread.is_alive(), "still waiting for the silent server"
    assert time.monotonic() - started < 6
    assert isinstance(outcome[0], requests.exceptions.RequestException)
    assert str(outcome[0]) == "The server sent no data for 1 seconds"
    assert server.seen == [kind]  # not once more, each attempt would wait the whole time again
    assert os.listdir(tmp_path) == []


@pytest.mark.parametrize("kind", ["silent", "stall"])
def test_cancel_works_while_the_server_is_silent(app, server, tmp_path, kind):
    target = tmp_path / "song.flac"
    target.write_bytes(OLD)
    thread, outcome = _in_thread(lambda: app.download(f"{server.url}/{kind}", str(target), skip_if_exists=False))
    time.sleep(0.7)
    assert thread.is_alive()

    app.names["_download_cancelled"] = True
    thread.join(3)

    assert not thread.is_alive(), "cancel had no effect"
    assert isinstance(outcome[0], DownloadCancelledError)
    assert os.listdir(tmp_path) == ["song.flac"]
    assert target.read_bytes() == OLD


def test_a_busy_server_cannot_hold_the_download_for_hours(app, server, tmp_path, short_limits):
    thread, outcome = _in_thread(lambda: app.download(f"{server.url}/busy", str(tmp_path / "song.flac")))
    thread.join(8)

    assert not thread.is_alive(), "still waiting for the time the server asked for"
    assert str(outcome[0]) == "The server answered with status 503"
    assert server.seen == ["busy"] * 4


def test_nothing_is_requested_after_cancel(app, server, tmp_path, short_limits):
    thread, _outcome = _in_thread(lambda: app.download(f"{server.url}/busy", str(tmp_path / "song.flac")))
    time.sleep(0.4)
    app.names["_download_cancelled"] = True
    thread.join(3)
    assert not thread.is_alive()

    time.sleep(1.5)  # the pause of the network thread ends in this time
    assert server.seen == ["busy"]


def test_connection_timeouts_are_tried_again_but_not_ten_times():
    from hires.file_download import CONNECT_ATTEMPTS, stop_retrying
    from urllib3.exceptions import ConnectTimeoutError, NewConnectionError, ProtocolError

    timeout = ConnectTimeoutError(None, "timed out")
    before = [types.SimpleNamespace(error=timeout)] * (CONNECT_ATTEMPTS - 1)

    assert not stop_retrying(timeout, before[1:])
    assert stop_retrying(timeout, before)
    assert not stop_retrying(NewConnectionError(None, "refused"), before)
    assert not stop_retrying(ProtocolError("reset"), before)


def test_a_server_silent_during_the_tls_handshake_is_tried_again(app, monkeypatch, tmp_path):
    from hires import file_download

    monkeypatch.setattr(file_download, "CONNECT_TIMEOUT", 0.3)
    app.session.mount("https://", app.session.get_adapter("http://127.0.0.1"))
    with socket.create_server(("127.0.0.1", 0)) as silent:
        connections = []

        def accept():
            try:
                while True:
                    connections.append(silent.accept()[0])
            except OSError:
                pass

        threading.Thread(target=accept, daemon=True).start()
        with pytest.raises(requests.exceptions.RequestException, match="^No connection to the server$"):
            app.download(f"https://127.0.0.1:{silent.getsockname()[1]}/x", str(tmp_path / "song.flac"))

    assert len(connections) == file_download.CONNECT_ATTEMPTS


def test_a_target_that_is_held_for_a_moment_is_replaced(monkeypatch, tmp_path):
    from hires import file_download

    part, target = tmp_path / "a.part", tmp_path / "song.flac"
    part.write_bytes(GOOD)
    held = [1, 1]
    real = os.replace

    def replace(source, destination):
        if held:
            held.pop()
            raise PermissionError(5, "Access is denied", str(source))
        return real(source, destination)

    monkeypatch.setattr(file_download.os, "replace", replace)
    file_download.put_in_place(part, target)
    assert target.read_bytes() == GOOD

    held.extend([1] * 9)
    with pytest.raises(PermissionError, match="^The file is open in another program"):
        file_download.put_in_place(target, part)


def _core(download_file, download_to_temp=lambda *a, **k: "temp/x"):
    return types.SimpleNamespace(download_file=download_file, download_to_temp=download_to_temp,
                                 tag_file=lambda path, image, *a, **k: image)


def test_a_missing_cover_or_booklet_does_not_end_the_album(capsys):
    from hires.file_download import keep_going_without_extras

    def refused(*_args, **_kwargs):
        raise OSError("The server answered with status 404")

    core = _core(refused, refused)
    keep_going_without_extras(core, DownloadCancelledError)

    assert core.download_file("u", "Album/cover.jpg", artwork_settings={}) is None
    assert core.download_file("u", "Album/Booklet.pdf") is None
    assert core.download_to_temp("u") == ""
    assert "cover.jpg not saved: The server answered with status 404" in capsys.readouterr().out
    # The artwork of a track: older cores do not catch it either, and would tag with a missing file.
    assert core.download_file("u", "temp/ab12", artwork_settings={}, indent_level=1) is None
    assert core.tag_file("Song.mp3", "temp/ab12", None) is None
    assert core.tag_file("Song.mp3", __file__, None) == __file__
    # Of a track the core has to know, also if it is called "cover".
    with pytest.raises(OSError):
        core.download_file("u", "Album/cover.flac", skip_if_exists=False)


def test_cancel_is_not_taken_for_a_missing_cover():
    from hires.file_download import keep_going_without_extras

    def cancelled(*_args, **_kwargs):
        raise DownloadCancelledError()

    core = _core(cancelled, cancelled)
    keep_going_without_extras(core, DownloadCancelledError)

    with pytest.raises(DownloadCancelledError):
        core.download_file("u", "Album/cover.jpg")
    with pytest.raises(DownloadCancelledError):
        core.download_to_temp("u")


def test_through_the_real_core(request, tmp_path):
    core = os.environ.get("ORPHEUSDL_CORE") or str(request.getfixturevalue("core_folder"))
    run = subprocess.run(
        [sys.executable, "-X", "utf8", str(REPO / "tests" / "file_download_core_run.py"), core, str(tmp_path)],
        capture_output=True, text=True, encoding="utf-8", timeout=90)
    assert run.returncode == 0, run.stderr[-3000:]
    results = json.loads(run.stdout.splitlines()[-1])

    assert results["good"]["files"] == ["Song.mp3"] and results["good"]["reason"] is None
    # A track without its artwork is still a complete, tagged track.
    assert results["no_artwork"]["files"] == ["Song.mp3"] and results["no_artwork"]["reason"] is None
    assert results["no_artwork"]["title"] == "Song"
    # A module that loads a track in parts, like TIDAL: one part refused is a failed track, not a shorter one.
    assert results["parts_good"]["files"] == ["Song.mp3"] and results["parts_good"]["reason"] is None
    for case, reason in {
        "refused": "status 403", "cut": "stopped before", "parts_refused": "status 403",
    }.items():
        result = results[case]
        assert result["result"] == "None", (case, result)
        assert result["files"] == [], (case, result)
        assert reason in result["reason"], (case, result)
        assert TOKEN not in json.dumps(result), (case, result)
    assert results["album_extras"] == {"raised": None, "files": []}
