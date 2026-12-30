"""installer/bootstrap_extras.py: the mp4decrypt download ends and leaves no half program behind."""

from __future__ import annotations

import io
import platform
import sys
import urllib.request
import zipfile
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "installer"))
import bootstrap_extras  # noqa: E402


def _serve(monkeypatch, content, seen):
    def urlopen(_request, timeout=None):
        seen["timeout"] = timeout
        return io.BytesIO(content)

    monkeypatch.setattr(urllib.request, "urlopen", urlopen)


def _bento4_zip(program):
    name = bootstrap_extras.MP4DECRYPT_ASSETS[platform.system()][0]
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w") as archive:
        archive.writestr(f"Bento4/bin/{name}", program)
    return name, buffer.getvalue()


def test_mp4decrypt_is_loaded_with_a_time_limit(monkeypatch, tmp_path):
    seen = {}
    name, content = _bento4_zip(b"program " * 1000)
    _serve(monkeypatch, content, seen)

    assert bootstrap_extras.ensure_mp4decrypt(tmp_path) is True

    assert (tmp_path / name).read_bytes() == b"program " * 1000
    assert seen["timeout"]


@pytest.mark.parametrize("damage", ["short", "changed"])
def test_a_damaged_archive_leaves_no_program(monkeypatch, tmp_path, damage):
    """The next run would take what is left for the finished program."""
    _name, content = _bento4_zip(b"program " * 1000)
    content = content[: len(content) // 2] if damage == "short" else content.replace(b"program ", b"prugram ", 1)
    _serve(monkeypatch, content, {})

    assert bootstrap_extras.ensure_mp4decrypt(tmp_path) is False

    assert list(tmp_path.iterdir()) == []
