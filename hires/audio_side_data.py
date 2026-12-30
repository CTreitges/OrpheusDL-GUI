"""What an audio file carries outside the tag mutagen hands over.

mutagen's ``File()`` gives one tag per file: ID3 for WAV, AIFF and MP3,
nothing for raw AAC. This module finds the rest, so that a conversion either
moves it or knows that it cannot: RIFF INFO, AIFF text chunks, markers and
other chunks, and the chapters of an MP4.

Context7: mutagen (quodlibet/mutagen) -- ``mutagen.mp4.Atoms``; the RIFF and
AIFF chunk layout is read here, because mutagen keeps its own reader private.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Dict, List, Optional, Tuple

#: Chunks that hold the audio itself or padding.
_WAV_PLAIN = {b"fmt ", b"data", b"fact", b"PEAK", b"JUNK", b"junk", b"PAD ", b"FLLR"}
_AIFF_PLAIN = {b"COMM", b"SSND", b"FVER", b"CHAN", b"FLLR"}

_INFO_NAMES = {
    b"INAM": "title", b"IART": "artist", b"IPRD": "album", b"ICMT": "comment", b"ICRD": "date",
    b"IGNR": "genre", b"ITRK": "tracknumber", b"IPRT": "tracknumber", b"ICOP": "copyright",
    b"ISFT": "encoder", b"ITCH": "encodedby", b"ILNG": "language",
    b"ISRC": "source",  # RIFF: who supplied it, not the ISRC code
}
_AIFF_NAMES = {b"NAME": "title", b"AUTH": "artist", b"(c) ": "copyright", b"ANNO": "comment"}


@dataclass
class SideData:
    fields: Dict[str, List[str]] = field(default_factory=dict)
    #: Things that were seen but have no text form; the original must stay.
    dropped: List[str] = field(default_factory=list)

    def add_text(self, name: str, raw: bytes, label: str) -> None:
        raw = raw.rstrip(b"\0 ")
        if not raw:
            return
        try:
            text = raw.decode("utf-8")
        except UnicodeDecodeError:  # the chunk names no encoding: a guess is no proof
            text = raw.decode("cp1252", "replace")
            self.dropped.append(f"{label} text in an unknown encoding")
        values = self.fields.setdefault(name, [])
        if text not in values:
            values.append(text)


def chunks(path: str) -> Tuple[bytes, List[Tuple[bytes, int, int]]]:
    """``(b"WAVE" | b"AIFF" | b"AIFC" | b"", [(id, data offset, size), ...])``.

    Sizes are cut to the end of the file; bytes after the last whole chunk that
    are not just padding come back as one chunk named ``b"????"``.
    """
    found: List[Tuple[bytes, int, int]] = []
    with open(path, "rb") as handle:
        end = handle.seek(0, 2)
        handle.seek(0)
        head = handle.read(12)
        order = {b"RIFF": "little", b"FORM": "big"}.get(head[:4])
        if order is None or head[8:12] not in (b"WAVE", b"AIFF", b"AIFC"):
            return b"", found
        at = 12
        while at < end:
            handle.seek(at)
            header = handle.read(8)
            if len(header) < 8 or not header[:4].strip(b"\0"):
                rest = header
                while rest and not rest.strip(b"\0"):
                    rest = handle.read(1 << 20)
                if rest:
                    found.append((b"????", at, end - at))
                break
            size = min(int.from_bytes(header[4:8], order), end - at - 8)
            found.append((header[:4], at + 8, size))
            at += 8 + size + (size & 1)
    return head[8:12], found


def read_chunk(path: str, offset: int, size: int) -> bytes:
    with open(path, "rb") as handle:
        handle.seek(offset)
        return handle.read(size)


def wav_format_tag(path: str) -> Optional[int]:
    """The format tag of a WAV (1 = PCM, 3 = float), also inside WAVE_FORMAT_EXTENSIBLE."""
    try:
        form, found = chunks(path)
        for chunk_id, offset, size in found:
            if form == b"WAVE" and chunk_id == b"fmt ":
                data = read_chunk(path, offset, min(size, 40))
                tag = int.from_bytes(data[:2], "little")
                if tag == 0xFFFE and len(data) >= 26:  # extensible: sub-format GUID
                    tag = int.from_bytes(data[24:26], "little")
                return tag
    except OSError:
        pass
    return None


def open_audio(path: str):
    """``mutagen.File``, except that it takes a raw AAC with an ID3 tag for an MP3."""
    import mutagen
    from mutagen.aac import AAC

    return AAC(path) if path.lower().endswith(".aac") else mutagen.File(path)


def read_chunks(path: str, has_id3: bool) -> SideData:
    """Text and markers in the chunks of a WAV or AIFF; empty for other files.

    ``has_id3``: mutagen read an ID3 chunk. It takes one at most, and none that
    is damaged or lies behind the size the header names.
    """
    side = SideData()
    id3_left = 1 if has_id3 else 0
    form, found = chunks(path)
    plain = _WAV_PLAIN if form == b"WAVE" else _AIFF_PLAIN
    for chunk_id, offset, size in found:
        if chunk_id in plain or not size:
            continue
        name = _printable(chunk_id)
        if name.upper() == "ID3":
            id3_left -= 1
            if id3_left < 0:
                side.dropped.append("unreadable ID3 chunk")
            continue
        if form == b"WAVE" and chunk_id == b"LIST":
            data = read_chunk(path, offset, size)
            if data[:4] == b"INFO":
                _read_info(data[4:], side)
            else:
                side.dropped.append(f"{_printable(data[:4])} chunk")
        elif form != b"WAVE" and chunk_id in _AIFF_NAMES:
            side.add_text(_AIFF_NAMES[chunk_id], read_chunk(path, offset, size), name)
        else:  # cue, smpl, bext, iXML, MARK, INST, COMT, ...
            side.dropped.append(f"{name} chunk")
    return side


def _printable(chunk_id: bytes) -> str:
    text = chunk_id.decode("latin-1").strip()
    return text if text.isascii() and text.isprintable() and text else "unknown"


def _read_info(data: bytes, side: SideData) -> None:
    at = 0
    while at + 8 <= len(data):
        key, size = data[at:at + 4], int.from_bytes(data[at + 4:at + 8], "little")
        if not key.isalnum() or at + 8 + size > len(data):
            break
        name = _INFO_NAMES.get(key, key.decode("ascii").lower())
        side.add_text(name, data[at + 8:at + 8 + size], "INFO")
        at += 8 + size + (size & 1)
    if data[at:].strip(b"\0"):
        side.dropped.append("INFO chunk (damaged)")


def mp4_tracks(path: str) -> Tuple[int, bool]:
    """``(number of tracks, has chapters)`` of an MP4: Nero ``chpl`` or a QuickTime chapter track."""
    from mutagen.mp4 import Atoms

    with open(path, "rb") as handle:
        atoms = Atoms(handle)
        if b"moov" not in atoms:
            return 0, False
        tracks = list(atoms[b"moov"].findall(b"trak"))
        chapters = b"moov.udta.chpl" in atoms
        for track in tracks:
            for child in track.children or ():
                if child.name == b"tref" and b"chap" in child.read(handle)[1]:
                    chapters = True
    return len(tracks), chapters
