"""Downloads tracks with the real core into a temp folder; run by test_existing_files.py.

    python existing_files_run.py <core folder> <work folder> <with|without>

Prints one JSON object: what is left in the folder after each case. Real files,
real HTTP from a server on 127.0.0.1; only the music service is replaced.
"""

import contextlib
import http.server
import io
import json
import os
import sys
import threading
import types
from pathlib import Path

core_folder, work, mode = Path(sys.argv[1]), Path(sys.argv[2]), sys.argv[3]
sys.path[:0] = [str(core_folder), str(Path(__file__).resolve().parents[1])]
os.chdir(work)

from orpheus import music_downloader as core  # noqa: E402
from utils.models import (  # noqa: E402
    CodecEnum, DownloadEnum, ModuleModes, Oprinter, Tags, TrackDownloadInfo, TrackInfo,
)

OLD = b"OLD MUSIC " * 20000
NEW = b"NEW MUSIC " * 20000
requests_seen = []


class Handler(http.server.BaseHTTPRequestHandler):
    def do_GET(self):  # noqa: N802
        requests_seen.append(self.path)
        body = {"/full": NEW, "/cut": NEW, "/small": b"error page"}.get(self.path)
        if body is None:
            self.send_error(404)
            return
        self.send_response(200)
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body[: len(body) // 2] if self.path == "/cut" else body)

    def log_message(self, *_args):
        pass


server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Handler)
threading.Thread(target=server.serve_forever, daemon=True).start()
BASE = f"http://127.0.0.1:{server.server_port}"


class Service:
    def __init__(self, source):
        self.source = source

    def get_track_info(self, track_id, quality_tier, codec_options, **_kwargs):
        return TrackInfo(name="Song", album="Album", album_id="1", artists=["Artist"], tags=Tags(),
                         codec=CodecEnum.MP3, cover_url="", release_year=2020)

    def get_track_download(self, track_id, quality_tier, codec_options=None, **_kwargs):
        if self.source.startswith("/"):
            return TrackDownloadInfo(download_type=DownloadEnum.URL, file_url=BASE + self.source)
        temp = work / "module.tmp"
        temp.write_bytes(NEW if self.source == "file" else b"broken")
        return TrackDownloadInfo(download_type=DownloadEnum.TEMP_FILE_PATH, temp_file_path=str(temp))


def run(name, source, setting="off", existing=True, **kwargs):
    folder = work / name
    folder.mkdir()
    # Like gui.py: "general" is a fixed list without the setting, "advanced" has it.
    settings = {
        "general": {"download_quality": "hifi", "progress_bar": False, "concurrent_downloads": 1},
        "formatting": {"track_filename_format": "{name}", "single_full_path_format": "{name}", "album_format": "{name}",
                       "playlist_format": "{name}", "enable_zfill": False, "force_album_format": False},
        "codecs": {"spatial_codecs": True, "proprietary_codecs": False},
        "covers": {"embed_cover": False, "save_external": False, "main_resolution": 100, "main_compression": "high"},
        "lyrics": {"embed_lyrics": False, "embed_synced_lyrics": False, "save_synced_lyrics": False},
        "playlist": {}, "artist_downloading": {}, "module_defaults": {"lyrics": "default", "covers": "default", "credits": "default"},
        "advanced": {} if setting == "missing" else {"ignore_existing_files": setting == "on"},
    }
    module = types.SimpleNamespace(service_name="Main", module_supported_modes=ModuleModes.download, flags=0)
    service = Service(source)
    downloader = core.Downloader(settings, {
        "module_list": {"main"}, "module_settings": {"main": module},
        "loaded_modules": {"main": service}, "module_loader": lambda _name: service,
    }, Oprinter(), str(folder))
    downloader.service, downloader.service_name = service, "main"
    track = folder / "Song.mp3"
    if existing:
        track.write_bytes(OLD)
    before = len(requests_seen)
    output = io.StringIO()
    with contextlib.redirect_stdout(output):
        try:
            result = downloader.download_track("1", album_location=str(folder) + os.sep, **kwargs)
        except Exception as exc:
            result = f"{type(exc).__name__}: {exc}"
    content = track.read_bytes() if track.exists() else None
    return {
        "track": "none" if content is None else "new" if b"NEW MUSIC" in content and len(content) >= len(NEW)
                 else "old" if content == OLD else "damaged",
        "files": sorted(p.name for p in folder.iterdir()),
        "loaded": len(requests_seen) - before,
        "result": str(result),
        "output": output.getvalue()[-600:],
    }


if mode == "with":
    from hires import existing_files

    assert existing_files.missing_hooks(core) == []
    existing_files.install(core)
    existing_files.install(core)  # gui.py may patch more than once

results = {}
for case, args in {
    "full": dict(source="/full"),
    "cut": dict(source="/cut"),
    "small": dict(source="/small"),
    "not_found": dict(source="/missing"),
    "temp_file": dict(source="file"),
    "temp_file_broken": dict(source="broken file"),
    "switch_on": dict(source="/full", setting="on"),
    "setting_missing": dict(source="/full", setting="missing"),
    "switch_on_no_file": dict(source="/full", setting="on", existing=False),
    "no_file_cut": dict(source="/cut", existing=False),
    "retry_full": dict(source="/full", setting="on", force_redownload=True),
    "retry_cut": dict(source="/cut", setting="on", force_redownload=True),
    "retry_cut_switch_off": dict(source="/cut", force_redownload=True),
}.items():
    results[case] = run(case, **args)
server.shutdown()
print(json.dumps(results))
