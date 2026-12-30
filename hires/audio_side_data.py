"""What an audio file carries outside the tag mutagen hands over.

mutagen's ``File()`` gives one tag per file: ID3 for WAV, AIFF and MP3,
nothing for raw AAC. This module finds the rest, so that a conversion either
moves it or knows that it cannot: RIFF INFO, AIFF text chunks, markers and
other chunks, and the chapters of an MP4.

Context7: mutagen (quodlibet/mutagen) -- ``mutagen.mp4.Atoms``; the RIFF and
AIFF chunk layout is read here, because mutagen keeps its own reader private.
"""

from __future__ import annotations

import io
import re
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

#: More chunks or texts than any real file has; the rest counts as unreadable,
#: so a crafted file cannot hold up a folder run.
_MAX_CHUNKS = 10_000
_MAX_TEXTS = 1_000


@dataclass
class SideData:
    fields: Dict[str, List[str]] = field(default_factory=dict)
    #: Things that were seen but have no text form; the original must stay.
    dropped: List[str] = field(default_factory=list)
    texts: int = 0

    def add_text(self, name: str, raw: bytes, label: str) -> None:
        raw = raw.rstrip(b"\0 ")
        if not raw:
            return
        self.texts += 1
        if self.texts > _MAX_TEXTS:
            self.dropped.append(f"{label} text beyond the first {_MAX_TEXTS}")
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
            if len(found) >= _MAX_CHUNKS:
                found.append((b"????", at, end - at))
                break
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

    if path.lower().endswith(".aac"):
        try:
            return AAC(path)
        except mutagen.MutagenError:
            pass  # an MP4 under the wrong name
    return mutagen.File(path)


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
            elif id3_lost_frames(read_chunk(path, offset, size)):
                side.dropped.append("unreadable ID3 frames")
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


def id3_problems(path: str) -> List[str]:
    """What mutagen skips without a word in the ID3v2 tag at the start of ``path``."""
    with open(path, "rb") as handle:
        head = handle.read(10)
        if len(head) < 10 or head[:3] != b"ID3":
            return []
        raw = head + handle.read(_syncsafe(head[6:10]))
        if head[5] & 0x10:  # footer
            handle.seek(10, 1)
        problems = ["second ID3 tag"] if handle.read(3) == b"ID3" else []
    if id3_lost_frames(raw):
        problems.append("unreadable ID3 frames")
    return problems


def id3_lost_frames(raw: bytes) -> bool:
    """True when the ID3v2 tag ``raw`` has more frames than mutagen hands over.

    mutagen drops a frame it cannot decode and the first of two equal lyrics
    silently, so the frame headers are counted here. Frames it merges or finds
    empty count as well: that keeps an original too many, never one too few.
    """
    from mutagen.id3 import ID3

    if len(raw) < 10 or raw[:3] != b"ID3":
        return False
    try:
        tag = ID3(io.BytesIO(raw), translate=False, load_v1=False)
    except Exception:
        return True
    if {frame.FrameID for frame in tag.values()} & {"RVAD", "EQUA", "TRDA"}:
        return True  # gone once mutagen translates the tag to ID3v2.4
    loaded = len(tag) + len(tag.unknown_frames)
    version, flags, data = raw[3], raw[5], raw[10:10 + _syncsafe(raw[6:10])]
    if version < 4 and flags & 0x80:  # unsynchronised as a whole
        data = data.replace(b"\xff\x00", b"\xff")
    if version > 2 and flags & 0x40:  # extended header
        data = data[_syncsafe(data[:4]) if version == 4 else 4 + int.from_bytes(data[:4], "big"):]
    # iTunes wrote plain sizes into v2.4 tags. The wrong way of reading them
    # runs off the frames early, so the higher count is the right one.
    ways = (_syncsafe, _plain) if version == 4 else (_plain,)
    return max(_count_frames(data, 3 if version == 2 else 4, size_of) for size_of in ways) > loaded


def _count_frames(data: bytes, width: int, size_of) -> int:
    header = 6 if width == 3 else 10
    at = count = 0
    while re.fullmatch(rb"[A-Z][A-Z0-9 ]+", data[at:at + width]) and at + header <= len(data):
        size = size_of(data[at + width:at + 2 * width])
        count += size > 0  # an empty frame says nothing
        at += header + size
    return count


def _syncsafe(raw: bytes) -> int:
    value = 0
    for byte in raw:
        value = value << 7 | byte & 0x7F
    return value


def _plain(raw: bytes) -> int:
    return int.from_bytes(raw, "big")


def _printable(chunk_id: bytes) -> str:
    text = chunk_id.decode("latin-1").strip()
    return text if text.isascii() and text.isprintable() and text.strip("?") else "unknown"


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
