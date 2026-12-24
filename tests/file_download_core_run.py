"""Tracks and album files through the real core with gui.py's download function; run by test_file_download.py.

    python file_download_core_run.py <core folder> <work folder>

Real HTTP from 127.0.0.1, only the music service is replaced. Prints one JSON object.
"""

import ast
import contextlib
import http.server
import io
import json
import os
import queue
import socket
import sys
import threading
import types
from pathlib import Path

core_folder, work = Path(sys.argv[1]).resolve(), Path(sys.argv[2])
REPO = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(core_folder), str(REPO)]
os.chdir(work)
(work / "temp").mkdir()
os.environ["NO_PROXY"] = os.environ["no_proxy"] = "127.0.0.1"
_resolve = socket.getaddrinfo


def _local_only(host, *args, **kwargs):
    assert host in ("127.0.0.1", "localhost"), f"real connection to {host}"
    return _resolve(host, *args, **kwargs)


socket.getaddrinfo = _local_only

from orpheus import music_downloader as core  # noqa: E402
import utils.utils as core_utils  # noqa: E402
from utils.models import (  # noqa: E402
    CodecEnum, DownloadEnum, ImageFileTypeEnum, ModuleModes, Oprinter, Tags, TrackDownloadInfo, TrackInfo,
)

MUSIC = (b"\xff\xfb\x90\x00" + bytes(413)) * 500  # silent MP3 frames, so tagging works


class Handler(http.server.BaseHTTPRequestHandler):
    def do_GET(self):  # noqa: N802
        kind = self.path.strip("/").split("?")[0]
        body = b"<Error>AccessDenied</Error>" if kind == "refused" else MUSIC
        self.send_response(403 if kind == "refused" else 200)
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body[: len(body) // 2] if kind == "cut" else body)

    def log_message(self, *_args):
        pass


server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Handler)
threading.Thread(target=server.serve_forever, daemon=True).start()


def address(kind):
    return f"http://127.0.0.1:{server.server_port}/{kind}?token=secret-token-0815"


class Service:
    def __init__(self, kind):
        self.kind = kind

    def get_track_info(self, track_id, quality_tier, codec_options, **_kwargs):
        return TrackInfo(name="Song", album="Album", album_id="1", artists=["Artist"], tags=Tags(),
                         codec=CodecEnum.MP3, cover_url=address("refused") if self.kind == "no_artwork" else "",
                         release_year=2020)

    def get_track_download(self, track_id, quality_tier, codec_options=None, **_kwargs):
        if not self.kind.startswith("parts"):
            return TrackDownloadInfo(download_type=DownloadEnum.URL, file_url=address("good" if self.kind == "no_artwork" else self.kind))
        kinds = ["good", "refused" if self.kind == "parts_refused" else "good", "good"]
        parts = [core_utils.download_to_temp(address(kind), extension="mp4") for kind in kinds]
        whole = work / "temp" / "whole.mp4"
        whole.write_bytes(b"".join(Path(part).read_bytes() for part in parts))
        return TrackDownloadInfo(download_type=DownloadEnum.TEMP_FILE_PATH, temp_file_path=str(whole))


def downloader_for(kind, folder):
    settings = {
        "general": {"download_quality": "hifi", "progress_bar": False, "concurrent_downloads": 1},
        "formatting": {"track_filename_format": "{name}", "single_full_path_format": "{name}", "album_format": "{name}",
                       "playlist_format": "{name}", "enable_zfill": False, "force_album_format": False},
        "codecs": {"spatial_codecs": True, "proprietary_codecs": False},
        "covers": {"embed_cover": True, "save_external": True, "save_animated_cover": True, "main_resolution": 100,
                   "main_compression": "high", "external_resolution": 100, "external_compression": "high",
                   "external_format": "jpg"},
        "lyrics": {"embed_lyrics": False, "embed_synced_lyrics": False, "save_synced_lyrics": False},
        "playlist": {}, "artist_downloading": {}, "advanced": {"ignore_existing_files": False},
        "module_defaults": {"lyrics": "default", "covers": "default", "credits": "default"},
    }
    module = types.SimpleNamespace(service_name="Main", module_supported_modes=ModuleModes.download, flags=0)
    service = Service(kind)
    downloader = core.Downloader(settings, {
        "module_list": {"main"}, "module_settings": {"main": module},
        "loaded_modules": {"main": service}, "module_loader": lambda _name: service,
    }, Oprinter(), str(folder))
    downloader.service, downloader.service_name = service, "main"
    downloader.full_settings = {"global": settings, "modules": {}}  # as gui.py does
    return downloader


tree = ast.parse((REPO / "gui.py").read_text(encoding="utf-8"))
patch = next(n for n in tree.body if isinstance(n, ast.FunctionDef) and n.name == "patch_download_file_for_cancellation")
names = {"_download_cancelled": False, "DownloadCancelledError": type("DownloadCancelledError", (Exception,), {}),
         "output_queue": queue.Queue()}
exec(compile(ast.Module(body=[patch], type_ignores=[]), "gui.py", "exec"), names)
names["patch_download_file_for_cancellation"]()

from hires import failure_reason  # noqa: E402
from mutagen.mp3 import MP3  # noqa: E402

results = {}
for kind in ("good", "no_artwork", "refused", "cut", "parts_good", "parts_refused"):
    folder = work / kind
    folder.mkdir()
    downloader = downloader_for(kind, folder)
    failure_reason.reset()
    output = io.StringIO()
    with contextlib.redirect_stdout(output):
        try:
            result = str(downloader.download_track("1", album_location=str(folder) + os.sep))
        except Exception as exc:
            result = f"{type(exc).__name__}: {exc}"
    reason = str(failure_reason.failed_track_error())
    results[kind] = {
        "result": result, "reason": None if reason == failure_reason.GENERIC_REASON and result != "None" else reason,
        "files": sorted(p.name for p in folder.iterdir() if p.name != "error.txt"),
        "output": output.getvalue()[-800:],
        "title": str(MP3(folder / "Song.mp3").get("TIT2")) if (folder / "Song.mp3").exists() else None,
    }

folder = work / "extras"
folder.mkdir()
album = types.SimpleNamespace(cover_url=address("refused"), cover_type=ImageFileTypeEnum.jpg,
                              animated_cover_url=address("refused"), description=None)
raised = None
try:
    downloader_for("good", folder)._download_album_files(str(folder) + os.sep, album)
except Exception as exc:
    raised = f"{type(exc).__name__}: {exc}"
results["album_extras"] = {"raised": raised, "files": sorted(p.name for p in folder.iterdir())}

server.shutdown()
print("\n" + json.dumps(results))
