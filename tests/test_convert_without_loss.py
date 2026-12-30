"""An original is only deleted when nothing it carries is lost (audit 2026-12-30).

Real files made by ffmpeg, converted by the real ``convert_file``. Each test
names what used to vanish without a word: RIFF INFO, AIFF text chunks, APEv2,
cue sheets, markers, chapters, Dolby streams with 2 channels in the header --
and the order "flushed, renamed, only then deleted".
"""

import os
import shutil
import struct
import subprocess
import sys

import pytest

REPO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, REPO)
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

pytest.importorskip("mutagen")
FFMPEG = shutil.which("ffmpeg")
FFPROBE = shutil.which("ffprobe")
pytestmark = pytest.mark.skipif(not (FFMPEG and FFPROBE), reason="ffmpeg/ffprobe not installed")

from hires import audio_convert as ac  # noqa: E402
from hires import convert_job, download_finish  # noqa: E402
from hires.audio_tags import read_tags  # noqa: E402
from test_audio_convert import PNG, ffprobe, make_tone  # noqa: E402


def add_chunk(path, chunk_id, data, order="little"):
    """Append one RIFF (little) or AIFF (big) chunk and fix the size in the header."""
    with open(path, "r+b") as handle:
        handle.seek(0, 2)
        handle.write(chunk_id + len(data).to_bytes(4, order) + data + b"\0" * (len(data) & 1))
        size = handle.tell() - 8
        handle.seek(4)
        handle.write(size.to_bytes(4, order))
    return path


def info_list(**items):
    body = b"INFO"
    for name, value in items.items():
        raw = (value if isinstance(value, bytes) else value.encode("utf-8")) + b"\0"
        body += name.encode() + struct.pack("<I", len(raw)) + raw + b"\0" * (len(raw) & 1)
    return body


def small_wav(tmp_path, name="t.wav"):
    return make_tone(str(tmp_path / name), rate=44100, bits=16, seconds=0.5)


def kept(result, *words):
    """The copy was made, the original is still there and the reason says why."""
    assert result.status == "converted", result.reason
    assert not result.removed_original and os.path.exists(result.source)
    assert result.reason.startswith("original kept"), result.reason
    for word in words:
        assert word in result.reason
    return True


# -- H1: tags outside ID3 --------------------------------------------------------

class TestRiffInfo:
    def test_convert_loss_info_tags_reach_the_flac(self, tmp_path):
        source = add_chunk(small_wav(tmp_path), b"LIST", info_list(
            INAM="Töne", IART="Sine Wave", IPRD="Crate", ITRK="3/12", IENG="Someone"))
        result = ac.convert_file(source, "flac", ffmpeg=FFMPEG)
        assert result.status == "converted" and result.removed_original, result.reason
        fields = read_tags(result.output).fields
        assert fields["title"] == ["Töne"] and fields["artist"] == ["Sine Wave"]
        assert fields["album"] == ["Crate"] and fields["ieng"] == ["Someone"]
        assert fields["tracknumber"] == ["3"] and fields["tracktotal"] == ["12"]

    def test_convert_loss_info_next_to_id3_reaches_the_aiff(self, tmp_path):
        from mutagen.id3 import TIT2
        from mutagen.wave import WAVE

        source = add_chunk(small_wav(tmp_path), b"LIST", info_list(INAM="Tone", IART="Only here"))
        wav = WAVE(source)
        wav.add_tags()
        wav.tags.add(TIT2(encoding=3, text=["Tone"]))
        wav.save()
        result = ac.convert_file(source, "aiff", ffmpeg=FFMPEG)
        assert result.removed_original, result.reason
        fields = read_tags(result.output).fields
        assert fields["title"] == ["Tone"] and fields["artist"] == ["Only here"]

    def test_convert_loss_info_that_contradicts_the_id3_keeps_the_original(self, tmp_path):
        from mutagen.id3 import TIT2
        from mutagen.wave import WAVE

        source = add_chunk(small_wav(tmp_path), b"LIST", info_list(INAM="Another title"))
        wav = WAVE(source)
        wav.add_tags()
        wav.tags.add(TIT2(encoding=3, text=["Tone"]))
        wav.save()
        assert kept(ac.convert_file(source, "aiff", ffmpeg=FFMPEG), "INFO", "title")

    def test_convert_loss_info_in_an_unknown_encoding_keeps_the_original(self, tmp_path):
        source = add_chunk(small_wav(tmp_path), b"LIST", info_list(INAM=b"T\xf6ne"))
        result = ac.convert_file(source, "flac", ffmpeg=FFMPEG)
        assert kept(result, "INFO")
        assert read_tags(result.output).fields["title"] == ["Töne"]

    def test_convert_loss_info_date_id3_cannot_express_stays_readable(self, tmp_path):
        source = add_chunk(small_wav(tmp_path), b"LIST", info_list(ICRD="Summer 1999"))
        result = ac.convert_file(source, "aiff", ffmpeg=FFMPEG)
        assert result.removed_original, result.reason
        assert "Summer 1999" in read_tags(result.output).fields["date"]


class TestMarkersAndBlocks:
    @pytest.mark.parametrize("chunk", [b"cue ", b"smpl", b"bext"])
    def test_convert_loss_wav_chunk_without_a_place_keeps_the_original(self, tmp_path, chunk):
        source = add_chunk(small_wav(tmp_path), chunk, struct.pack("<I", 1) + b"\1" * 598)
        assert kept(ac.convert_file(source, "flac", ffmpeg=FFMPEG), chunk.decode().strip())

    def test_convert_loss_padding_chunks_do_not_keep_the_original(self, tmp_path):
        source = small_wav(tmp_path)
        for chunk in (b"JUNK", b"PAD "):
            add_chunk(source, chunk, b"\0" * 10)
        assert ac.convert_file(source, "flac", ffmpeg=FFMPEG).removed_original

    def test_convert_loss_aiff_text_moves_and_markers_keep_the_original(self, tmp_path):
        plain = add_chunk(make_tone(str(tmp_path / "a.aiff"), rate=44100, seconds=0.5, codec="pcm_s16be"),
                          b"NAME", b"Tone", "big")
        result = ac.convert_file(plain, "flac", ffmpeg=FFMPEG)
        assert result.removed_original, result.reason
        assert read_tags(result.output).fields["title"] == ["Tone"]
        marked = add_chunk(make_tone(str(tmp_path / "b.aiff"), rate=44100, seconds=0.5, codec="pcm_s16be"),
                           b"MARK", b"\0\1\0\1\0\0\0\7\3cue", "big")
        assert kept(ac.convert_file(marked, "flac", ffmpeg=FFMPEG), "MARK")

    def test_convert_loss_flac_cue_sheet_keeps_the_original(self, tmp_path):
        from mutagen.flac import FLAC, CueSheet, CueSheetTrack, CueSheetTrackIndex

        source = make_tone(str(tmp_path / "album.flac"), rate=44100, bits=16, seconds=0.5)
        audio = FLAC(source)
        sheet = CueSheet(None)
        track = CueSheetTrack(1, 0)
        track.indexes.append(CueSheetTrackIndex(1, 0))
        sheet.tracks.extend([track, CueSheetTrack(170, 22050)])
        audio.cuesheet = sheet
        audio.metadata_blocks.append(sheet)
        audio.save()
        assert FLAC(source).cuesheet is not None
        assert kept(ac.convert_file(source, "wav", ffmpeg=FFMPEG), "cue sheet")


    def test_convert_loss_flac_application_block_keeps_the_original(self, tmp_path):
        source = make_tone(str(tmp_path / "t.flac"), rate=44100, bits=16, seconds=0.5)
        data = open(source, "rb").read()
        block = b"\x02" + (8).to_bytes(3, "big") + b"riffDATA"  # type 2 = APPLICATION
        with open(source, "wb") as handle:  # right behind the stream info
            handle.write(data[:42] + block + data[42:])
        assert kept(ac.convert_file(source, "wav", ffmpeg=FFMPEG), "application")

    @pytest.mark.parametrize("raw", [b"id3 \x0a\0\0\0damaged...", b"\0" * 8 + b"LIST"])
    def test_convert_loss_chunks_nobody_can_read_keep_the_original(self, tmp_path, raw):
        source = small_wav(tmp_path)
        with open(source, "ab") as handle:
            handle.write(raw)
        assert kept(ac.convert_file(source, "flac", ffmpeg=FFMPEG))

    def test_convert_loss_a_second_id3_chunk_keeps_the_original(self, tmp_path):
        from mutagen.id3 import TIT2
        from mutagen.wave import WAVE

        source = small_wav(tmp_path)
        wav = WAVE(source)
        wav.add_tags()
        wav.tags.add(TIT2(encoding=3, text=["Tone"]))
        wav.save()
        add_chunk(source, b"id3 ", b"ID3\x04\0\0\0\0\0\0")
        assert kept(ac.convert_file(source, "aiff", ffmpeg=FFMPEG), "ID3 chunk")

    def test_convert_loss_an_id3_chunk_that_names_a_wrong_size_still_converts(self, tmp_path):
        frame = b"TIT2" + (5).to_bytes(4, "big") + b"\0\0\0Tone"
        source = add_chunk(small_wav(tmp_path), b"id3 ", b"ID3\x03\0\0" + bytes([0, 0, 0, len(frame) + 10]) + frame)
        add_chunk(source, b"JUNK", b"\0" * 20)  # mutagen reads on into this one
        result = ac.convert_file(source, "flac", ffmpeg=FFMPEG)
        assert result.status == "converted", result
        assert result.removed_original or kept(result)

    def test_convert_loss_damaged_info_keeps_the_original(self, tmp_path):
        source = add_chunk(small_wav(tmp_path), b"LIST", info_list(INAM="Tone") + b"IART\xff\0\0\0cut")
        result = ac.convert_file(source, "flac", ffmpeg=FFMPEG)
        assert kept(result, "damaged") and read_tags(result.output).fields["title"] == ["Tone"]


class TestEveryValueArrives:
    """Found by the review: values that overwrote each other on the way."""

    BACK = PNG + b"back"

    @pytest.mark.parametrize("target", ["wav", "aiff"])
    def test_convert_loss_front_and_back_cover_both_arrive(self, tmp_path, target):
        from mutagen.flac import FLAC, Picture

        source = make_tone(str(tmp_path / "t.flac"), rate=44100, bits=16, seconds=0.5)
        audio = FLAC(source)
        for kind, data in ((3, PNG), (4, self.BACK)):
            picture = Picture()
            picture.data, picture.mime, picture.type = data, "image/png", kind
            audio.add_picture(picture)
        audio.save()
        result = ac.convert_file(source, target, ffmpeg=FFMPEG)
        assert result.removed_original, result.reason
        assert {(c.kind, c.data) for c in read_tags(result.output).covers} == {(3, PNG), (4, self.BACK)}

    def test_convert_loss_mp4_fields_with_one_name_both_arrive(self, tmp_path):
        from mutagen.mp4 import MP4, MP4FreeForm

        source = make_tone(str(tmp_path / "t.m4a"), rate=44100, seconds=0.5)
        audio = MP4(source)
        audio["\xa9ART"] = ["Main"]
        audio["----:com.apple.iTunes:ARTIST"] = [MP4FreeForm(b"Other")]
        audio["cpil"] = True
        audio["pgap"] = True
        audio.save()
        result = ac.convert_file(source, "aiff", ffmpeg=FFMPEG)
        assert result.removed_original, result.reason
        fields = read_tags(result.output).fields
        assert sorted(fields["artist"]) == ["Main", "Other"]
        assert fields["compilation"] == ["1"] and fields["pgap"] == ["1"]

    def test_convert_loss_mp4_tags_mutagen_cannot_name_keep_the_original(self, tmp_path):
        plain = make_tone(str(tmp_path / "plain.m4a"), rate=44100, seconds=0.5)
        source = str(tmp_path / "t.m4a")
        subprocess.run([FFMPEG, "-hide_banner", "-loglevel", "error", "-i", plain, "-c", "copy", "-metadata",
                        "title=Tone", "-movflags", "use_metadata_tags", "-f", "mp4", source], check=True)
        assert kept(ac.convert_file(source, "aiff", ffmpeg=FFMPEG), "without a name")

    def test_convert_loss_mp4_with_a_second_track_keeps_the_original(self, tmp_path):
        plain = make_tone(str(tmp_path / "plain.m4a"), rate=44100, seconds=0.5)
        source = str(tmp_path / "t.m4a")
        subprocess.run([FFMPEG, "-hide_banner", "-loglevel", "error", "-i", plain, "-map", "0:a", "-map", "0:a",
                        "-c", "copy", source], check=True)
        assert kept(ac.convert_file(source, "flac", ffmpeg=FFMPEG), "additional tracks")

    def test_convert_loss_track_numbers(self, tmp_path):
        from mutagen.flac import FLAC

        def run(name, **tags):
            source = make_tone(str(tmp_path / name), rate=44100, bits=16, seconds=0.3)
            audio = FLAC(source)
            audio.update(tags)
            audio.save()
            return ac.convert_file(source, "aiff", ffmpeg=FFMPEG)

        twice = run("a.flac", tracknumber="3/12", tracktotal="12")
        assert twice.removed_original, twice.reason
        fields = read_tags(twice.output).fields
        assert (fields["tracknumber"], fields["tracktotal"]) == (["3"], ["12"])
        assert kept(run("b.flac", tracknumber=["3", "5"]), "tracknumber")

    def test_convert_loss_info_with_both_track_fields(self, tmp_path):
        source = add_chunk(small_wav(tmp_path), b"LIST", info_list(ITRK="3", IPRT="3/12"))
        result = ac.convert_file(source, "aiff", ffmpeg=FFMPEG)
        assert result.removed_original, result.reason
        assert read_tags(result.output).fields["tracktotal"] == ["12"]

    def test_convert_loss_names_flac_does_not_allow_keep_the_original(self, tmp_path):
        from mutagen.id3 import TIPL, TIT2, TXXX
        from mutagen.mp3 import MP3

        source = make_tone(str(tmp_path / "t.mp3"), rate=44100, seconds=0.5, codec="libmp3lame")
        audio = MP3(source)
        audio.tags.add(TIT2(encoding=3, text=["Tone"]))
        audio.tags.add(TXXX(encoding=3, desc="Stückzahl", text=["7"]))
        audio.tags.add(TIPL(encoding=3, people=[["producer", "Someone"]]))
        audio.save()
        result = ac.convert_file(source, "flac", ffmpeg=FFMPEG)
        assert kept(result, "stückzahl", "TIPL")
        assert read_tags(result.output).fields["title"] == ["Tone"]

    def test_convert_loss_unreadable_id3_frames_keep_the_original(self, tmp_path):
        from mutagen.id3 import ID3

        source = make_tone(str(tmp_path / "t.mp3"), rate=44100, seconds=0.5, codec="libmp3lame")
        ID3(source).delete(source)
        frame = b"QQQQ" + (4).to_bytes(4, "big") + b"\0\0data"
        data = open(source, "rb").read()
        with open(source, "wb") as handle:
            handle.write(b"ID3\x04\0\0" + bytes([0, 0, 0, len(frame)]) + frame + data)
        assert kept(ac.convert_file(source, "aiff", ffmpeg=FFMPEG), "unreadable ID3")

    @staticmethod
    def raw_mp3(tmp_path, *tags, version=3):
        """An MP3 with hand-made ID3v2 tags in front: ``[(frame id, body), ...]`` each."""
        from mutagen.id3 import ID3

        source = make_tone(str(tmp_path / "t.mp3"), rate=44100, seconds=0.5, codec="libmp3lame")
        ID3(source).delete(source)

        def syncsafe(size):
            return bytes(size >> shift & 0x7F for shift in (21, 14, 7, 0))

        head = b""
        for frames in tags:
            body = b"".join(name + (syncsafe(len(data)) if version == 4 else len(data).to_bytes(4, "big"))
                            + b"\0\0" + data for name, data in frames)
            head += b"ID3" + bytes([version, 0, 0]) + syncsafe(len(body)) + body
        data = open(source, "rb").read()
        with open(source, "wb") as handle:
            handle.write(head + data)
        return source

    @pytest.mark.parametrize("version", [3, 4])
    def test_convert_loss_a_damaged_id3_title_keeps_the_original(self, tmp_path, version):
        cover = b"\0image/png\0\x03\0" + PNG + b"\0" * 300  # big: v2.3 and v2.4 write its size differently
        source = self.raw_mp3(tmp_path, [(b"APIC", cover), (b"TIT2", b"\x09Tone"), (b"TPE1", b"\0Artist")],
                              version=version)
        assert kept(ac.convert_file(source, "aiff", ffmpeg=FFMPEG), "unreadable ID3 frames")

    def test_convert_loss_a_second_id3_tag_keeps_the_original(self, tmp_path):
        source = self.raw_mp3(tmp_path, [(b"TPE1", b"\0Artist")], [(b"TIT2", b"\0Tone")])
        assert kept(ac.convert_file(source, "aiff", ffmpeg=FFMPEG), "second ID3 tag")

    def test_convert_loss_an_old_volume_frame_keeps_the_original(self, tmp_path):
        source = self.raw_mp3(tmp_path, [(b"TIT2", b"\0Tone"), (b"RVAD", b"\x03\x10" + b"\0\x01" * 4)])
        assert kept(ac.convert_file(source, "aiff", ffmpeg=FFMPEG), "unreadable ID3 frames")

    @pytest.mark.parametrize("version", [3, 4])
    def test_convert_loss_a_sound_id3_tag_does_not_keep_the_original(self, tmp_path, version):
        """The frame count must not cry wolf: old years, comments, two pictures, big frames."""
        cover = b"\0image/png\0\x03\0" + PNG + b"\0" * 300
        date = [(b"TYER", b"\x002020"), (b"TDAT", b"\x000105")] if version == 3 else [(b"TDRC", b"\x002020-05-01")]
        source = self.raw_mp3(tmp_path, [
            (b"TIT2", b"\0Tone"), *date, (b"TXXX", b"\0A\0B"), (b"COMM", b"\0engiTunNORM\x00 0001"),
            (b"APIC", cover), (b"APIC", cover + b"2")], version=version)
        result = ac.convert_file(source, "flac", ffmpeg=FFMPEG)
        assert result.removed_original, result.reason
        fields = read_tags(result.output).fields
        assert fields["date"] == ["2020-05-01"] and fields["itunnorm"] == [" 0001"]

    def test_convert_loss_flac_cover_stored_as_text_arrives(self, tmp_path):
        import base64
        from mutagen.flac import FLAC, Picture

        source = make_tone(str(tmp_path / "t.flac"), rate=44100, bits=16, seconds=0.5)
        picture = Picture()
        picture.data, picture.mime, picture.type = PNG, "image/png", 3
        audio = FLAC(source)
        audio["metadata_block_picture"] = base64.b64encode(picture.write()).decode()
        audio.save()
        result = ac.convert_file(source, "wav", ffmpeg=FFMPEG)
        assert result.removed_original, result.reason
        assert [c.data for c in read_tags(result.output).covers] == [PNG]

    def test_convert_loss_a_field_read_back_under_its_other_name_counts(self, tmp_path):
        from mutagen.id3 import TXXX
        from mutagen.mp3 import MP3

        source = make_tone(str(tmp_path / "t.mp3"), rate=44100, seconds=0.5, codec="libmp3lame")
        audio = MP3(source)
        audio.tags.add(TXXX(encoding=3, desc="description", text=["From a video"]))
        audio.save()
        result = ac.convert_file(source, "flac", ffmpeg=FFMPEG)
        assert result.removed_original, result.reason
        assert read_tags(result.output).fields["comment"] == ["From a video"]

    def test_convert_loss_an_empty_field_does_not_keep_the_original(self, tmp_path):
        from mutagen.flac import FLAC

        source = make_tone(str(tmp_path / "t.flac"), rate=44100, bits=16, seconds=0.5)
        audio = FLAC(source)
        audio.update({"title": "Tone", "album": ""})
        audio.save()
        result = ac.convert_file(source, "aiff", ffmpeg=FFMPEG)
        assert result.removed_original, result.reason

    def test_convert_loss_an_mp4_called_aac_still_converts(self, tmp_path):
        source = make_tone(str(tmp_path / "t.m4a"), rate=44100, seconds=0.5)
        source = shutil.move(source, str(tmp_path / "t.aac"))
        assert ac.convert_file(source, "flac", ffmpeg=FFMPEG).removed_original

    def test_convert_loss_a_field_that_does_not_arrive_keeps_the_original(self, tmp_path, monkeypatch):
        """The read-back, with a writer that forgets everything."""
        from hires import audio_tags
        from test_audio_convert import tag_flac

        source = make_tone(str(tmp_path / "t.flac"), rate=44100, bits=16, seconds=0.5)
        tag_flac(source)
        monkeypatch.setattr(audio_tags, "_write", lambda *_a: [])
        assert kept(ac.convert_file(source, "aiff", ffmpeg=FFMPEG), "artist", "cover")


class TestApeAndRawAac:
    def test_convert_loss_apev2_of_an_mp3_reaches_flac_and_aiff(self, tmp_path):
        from mutagen.apev2 import APEv2, APEValue, BINARY

        for target in ("flac", "aiff"):
            source = make_tone(str(tmp_path / f"{target}.mp3"), rate=44100, seconds=0.5, codec="libmp3lame")
            from mutagen.id3 import ID3
            ID3(source).delete(source)
            ape = APEv2()
            ape.update({"Title": "Tone", "Album Artist": "Various", "Track": "4/9", "Year": "2020",
                        "MP3GAIN_MINMAX": "100,200"})
            ape["Cover Art (Front)"] = APEValue(b"cover.png\0" + PNG, BINARY)
            ape.save(source)
            result = ac.convert_file(source, target, ffmpeg=FFMPEG)
            assert result.removed_original, result.reason
            tags = read_tags(result.output)
            assert tags.fields["title"] == ["Tone"] and tags.fields["albumartist"] == ["Various"]
            assert tags.fields["tracknumber"] == ["4"] and tags.fields["tracktotal"] == ["9"]
            assert tags.fields["date"] == ["2020"] and tags.fields["mp3gain_minmax"] == ["100,200"]
            assert tags.covers[0].data == PNG and tags.covers[0].mime == "image/png"

    def test_convert_loss_id3_of_a_raw_aac_reaches_the_flac(self, tmp_path):
        from mutagen.id3 import ID3, TIT2

        source = make_tone(str(tmp_path / "t.aac"), rate=44100, codec="aac")
        tags = ID3()
        tags.add(TIT2(encoding=3, text=["Tone"]))
        tags.save(source)
        assert ac.probe(source).codec == "aac", "mutagen alone takes it for an MP3"
        result = ac.convert_file(source, "flac", ffmpeg=FFMPEG)
        assert result.removed_original, result.reason
        assert read_tags(result.output).fields["title"] == ["Tone"]

    def test_convert_loss_binary_ape_item_keeps_the_original(self, tmp_path):
        from mutagen.apev2 import APEv2, APEValue, BINARY

        source = make_tone(str(tmp_path / "t.mp3"), rate=44100, seconds=0.5, codec="libmp3lame")
        ape = APEv2()
        ape["Some Tool"] = APEValue(b"\x00\x01\x02", BINARY)
        ape.save(source)
        assert kept(ac.convert_file(source, "aiff", ffmpeg=FFMPEG), "Some Tool")


class TestChapters:
    @staticmethod
    def book(tmp_path, ext):
        meta = tmp_path / "chapters.txt"
        meta.write_text(";FFMETADATA1\n" + "".join(
            f"[CHAPTER]\nTIMEBASE=1/1000\nSTART={i * 500}\nEND={i * 500 + 500}\ntitle=Part {i}\n"
            for i in range(2)), encoding="utf-8")
        plain = make_tone(str(tmp_path / f"plain{ext}"), rate=44100, seconds=1.0,
                          codec="aac" if ext == ".m4a" else "libmp3lame")
        source = str(tmp_path / f"book{ext}")
        subprocess.run([FFMPEG, "-hide_banner", "-loglevel", "error", "-i", plain, "-i", str(meta),
                        "-map", "0:a", "-map_chapters", "1", "-c", "copy", source], check=True)
        return source

    def skipped(self, source):
        result = ac.convert_file(source, "aiff", ffmpeg=FFMPEG)
        assert result.status == "skipped" and "chapter" in result.reason, result
        assert os.path.exists(source) and not os.path.exists(ac.output_path_for(source, "aiff"))

    @pytest.mark.parametrize("ext", [".m4a", ".mp3"])
    def test_convert_loss_a_book_with_chapters_is_left_alone(self, tmp_path, ext):
        self.skipped(self.book(tmp_path, ext))

    def test_convert_loss_a_quicktime_chapter_track_counts_too(self, tmp_path):
        source = self.book(tmp_path, ".m4a")
        data = open(source, "rb").read()
        assert data.count(b"chpl") == 1
        with open(source, "wb") as handle:
            handle.write(data.replace(b"chpl", b"free"))
        self.skipped(source)

    def test_convert_loss_chapters_written_as_text_count_too(self, tmp_path):
        from mutagen.flac import FLAC

        source = make_tone(str(tmp_path / "t.flac"), rate=44100, bits=16, seconds=0.5)
        audio = FLAC(source)
        audio.update({"CHAPTER001": "00:00:00.000", "CHAPTER001NAME": "Part 0"})
        audio.save()
        self.skipped(source)

    def test_convert_loss_the_user_is_told_why(self, tmp_path):
        source = self.book(tmp_path, ".m4a")
        os.remove(tmp_path / "plain.m4a")
        marked = add_chunk(small_wav(tmp_path), b"cue ", struct.pack("<I", 1) + b"\1" * 24)
        summary = ac.convert_paths([source, marked], "flac", ffmpeg=FFMPEG)
        lines = []
        download_finish._log_summary(summary, "flac", lines.append)
        for text in ("\n".join(lines), convert_job.summary_text(summary, "flac")):
            assert "book.m4a" in text and "chapter" in text
            assert "t.wav" in text and "original kept" in text


# -- H2: only known stereo formats ----------------------------------------------------

class TestSpatialByCodec:
    def test_convert_loss_dolby_with_two_channels_is_left_alone(self, tmp_path):
        source = make_tone(str(tmp_path / "atmos.m4a.mp4"), rate=48000, codec="eac3")
        source = shutil.move(source, str(tmp_path / "atmos.m4a"))
        info = ac.probe(source)
        assert (info.codec, info.channels) == ("ec-3", 2), "the case the channel count cannot catch"
        result = ac.convert_file(source, "wav", ffmpeg=FFMPEG)
        assert result.status == "skipped" and "spatial" in result.reason
        assert sorted(os.listdir(tmp_path)) == ["atmos.m4a"]

    @pytest.mark.parametrize("codec", ["ac-3", "ec-3", "ac-4", "mha1", "mp4a.a6", "something new"])
    def test_convert_loss_unknown_codec_is_left_alone(self, tmp_path, monkeypatch, codec):
        source = make_tone(str(tmp_path / "t.m4a"), rate=44100, seconds=0.5)
        from mutagen.mp4 import MP4Info

        monkeypatch.setattr(MP4Info, "codec", property(lambda _s: codec, lambda _s, _v: None), raising=False)
        result = ac.convert_file(source, "flac", ffmpeg=FFMPEG)
        assert result.status == "skipped" and "spatial" in result.reason and os.path.exists(source)

    def test_convert_loss_dolby_inside_a_wav_is_left_alone(self, tmp_path):
        source = make_tone(str(tmp_path / "t.wav"), rate=48000, codec="ac3")
        result = ac.convert_file(source, "flac", ffmpeg=FFMPEG)
        assert result.status == "skipped" and "spatial" in result.reason, result


    def test_convert_loss_dolby_hidden_in_a_pcm_wav_is_left_alone(self, tmp_path):
        """A DTS or Dolby CD as WAV: the header says PCM stereo, ffmpeg decodes 5.1."""
        import wave

        raw = str(tmp_path / "stream.spdif")
        subprocess.run([FFMPEG, "-hide_banner", "-loglevel", "error", "-f", "lavfi", "-i",
                        "sine=frequency=440:sample_rate=48000:duration=2", "-ac", "6", "-c:a", "ac3",
                        "-f", "spdif", raw], check=True)
        source = str(tmp_path / "cd.wav")
        with wave.open(source, "wb") as handle:
            handle.setparams((2, 2, 48000, 0, "NONE", ""))
            handle.writeframes(open(raw, "rb").read())
        assert (ac.probe(source).codec, ac.probe(source).channels) == ("pcm", 2)
        result = ac.convert_file(source, "flac", ffmpeg=FFMPEG)
        assert result.status == "failed" and "channels changed (2 → 6)" in result.reason, result
        assert os.path.exists(source)


# -- M2: on the disk before the original goes --------------------------------------------

class TestFlushedBeforeDelete:
    @pytest.fixture(autouse=True)
    def plain_fsync(self, monkeypatch):
        """macOS flushes with fcntl first; refuse that, so os.fsync can be watched."""
        if sys.platform == "darwin":
            import fcntl

            def refuse(*_a):
                raise OSError(45, "Operation not supported")

            monkeypatch.setattr(fcntl, "fcntl", refuse)

    def test_convert_loss_macos_flushes_the_drive_cache(self, tmp_path, monkeypatch):
        import types

        calls = []
        fake = types.SimpleNamespace(F_FULLFSYNC=51, fcntl=lambda _fd, what: calls.append(what))
        monkeypatch.setitem(sys.modules, "fcntl", fake)
        monkeypatch.setattr(sys, "platform", "darwin")
        path = tmp_path / "x"
        path.write_bytes(b"x")
        ac._flush(str(path))
        assert calls == [51]

    def test_convert_loss_macos_write_error_is_not_glossed_over(self, tmp_path, monkeypatch):
        import types

        def broken(_fd, _what):
            raise OSError(5, "Input/output error")

        monkeypatch.setitem(sys.modules, "fcntl", types.SimpleNamespace(F_FULLFSYNC=51, fcntl=broken))
        monkeypatch.setattr(sys, "platform", "darwin")
        path = tmp_path / "x"
        path.write_bytes(b"x")
        with pytest.raises(OSError):
            ac._flush(str(path))

    @pytest.mark.skipif(sys.platform == "win32", reason="Windows has no folder flush")
    def test_convert_loss_a_drive_without_folder_flush_still_replaces(self, tmp_path, monkeypatch):
        source = small_wav(tmp_path)
        output = ac.output_path_for(source, "flac")
        real_fsync = os.fsync

        def fsync(fd):
            if os.path.exists(output):
                raise OSError(22, "Invalid argument")
            real_fsync(fd)

        monkeypatch.setattr(os, "fsync", fsync)
        assert ac.convert_file(source, "flac", ffmpeg=FFMPEG).removed_original

    def test_convert_loss_windows_flushes_the_renamed_file(self, tmp_path, monkeypatch):
        flushed = []
        monkeypatch.setattr(ac, "_flush", flushed.append)
        monkeypatch.setattr(sys, "platform", "win32")
        ac._flush_name(str(tmp_path / "new.flac"))
        assert flushed == [str(tmp_path / "new.flac")]

    def test_convert_loss_order_is_flush_rename_flush_delete(self, tmp_path, monkeypatch):
        source = small_wav(tmp_path)
        output = ac.output_path_for(source, "flac")
        steps = []
        real_fsync, real_rename, real_remove = os.fsync, ac._rename_no_replace, os.remove

        def fsync(fd):
            steps.append("flush new name" if os.path.exists(output) else "flush data")
            real_fsync(fd)

        def rename(*args):
            steps.append("rename")
            real_rename(*args)

        def remove(path):
            if path == source:
                steps.append("delete original")
            real_remove(path)

        monkeypatch.setattr(os, "fsync", fsync)
        monkeypatch.setattr(ac, "_rename_no_replace", rename)
        monkeypatch.setattr(os, "remove", remove)
        assert ac.convert_file(source, "flac", ffmpeg=FFMPEG).removed_original
        # macOS flushes the new file once more after its folder.
        assert list(dict.fromkeys(steps)) == ["flush data", "rename", "flush new name", "delete original"]

    def test_convert_loss_a_failed_flush_keeps_the_original(self, tmp_path, monkeypatch):
        source = small_wav(tmp_path)

        def broken(_fd):
            raise OSError(5, "Input/output error")

        monkeypatch.setattr(os, "fsync", broken)
        result = ac.convert_file(source, "flac", ffmpeg=FFMPEG)
        assert result.status == "failed" and "could not save" in result.reason
        assert os.listdir(tmp_path) == ["t.wav"]

    def test_convert_loss_a_failed_flush_of_the_new_name_keeps_the_original(self, tmp_path, monkeypatch):
        source = small_wav(tmp_path)
        output = ac.output_path_for(source, "flac")
        real_fsync = os.fsync

        def fsync(fd):
            if os.path.exists(output):
                raise OSError(5, "Input/output error")
            real_fsync(fd)

        monkeypatch.setattr(os, "fsync", fsync)
        assert kept(ac.convert_file(source, "flac", ffmpeg=FFMPEG), "Input/output error")


class TestDoubtKeepsTheOriginal:
    def test_convert_loss_an_edit_during_the_conversion_survives(self, tmp_path, monkeypatch):
        source = small_wav(tmp_path)
        real_run = ac._run

        def run(*args):
            outcome = real_run(*args)
            add_chunk(source, b"LIST", info_list(INAM="Edited meanwhile"))
            return outcome

        monkeypatch.setattr(ac, "_run", run)
        assert kept(ac.convert_file(source, "flac", ffmpeg=FFMPEG), "changed during")

    def test_convert_loss_errors_ffmpeg_skips_keep_the_original(self, tmp_path):
        source = make_tone(str(tmp_path / "t.m4a"), rate=44100, seconds=4.0)
        size = os.path.getsize(source)
        with open(source, "r+b") as handle:
            handle.seek(size // 2)
            handle.write(b"\xa5" * 3000)
        assert kept(ac.convert_file(source, "flac", ffmpeg=FFMPEG), "ffmpeg found errors")

    def test_convert_loss_a_flac_without_a_length_keeps_the_original(self, tmp_path):
        source = make_tone(str(tmp_path / "t.flac"), rate=44100, bits=16, seconds=1.0)
        with open(source, "r+b") as handle:  # total samples: the last 36 bits before the MD5
            handle.seek(8 + 13)
            first = handle.read(1)[0]
            handle.seek(8 + 13)
            handle.write(bytes([first & 0xF0]) + b"\0" * 4)
        assert ac.probe(source).duration == 0
        assert kept(ac.convert_file(source, "wav", ffmpeg=FFMPEG), "no length")


class TestHostileFiles:
    def test_convert_loss_thousands_of_info_texts_do_not_hold_up_the_run(self, tmp_path):
        import time

        entries = b"".join(b"ICMT" + struct.pack("<I", 6) + b"%05d\0" % i for i in range(60000))
        source = add_chunk(small_wav(tmp_path), b"LIST", b"INFO" + entries)
        started = time.monotonic()
        tags = read_tags(source)
        assert time.monotonic() - started < 5, "28 s before the limit"
        assert len(tags.fields["comment"]) <= 1000 and any("beyond" in d for d in tags.dropped)

    def test_convert_loss_tag_content_cannot_forge_log_lines(self, tmp_path):
        from mutagen.id3 import PRIV
        from mutagen.mp3 import MP3

        source = make_tone(str(tmp_path / "t.mp3"), rate=44100, seconds=0.5, codec="libmp3lame")
        audio = MP3(source)
        audio.tags.add(PRIV(owner="x", data=b"\n|RED|forged\x00" * 5000))
        audio.save()
        result = ac.convert_file(source, "flac", ffmpeg=FFMPEG)
        assert kept(result, "PRIV") and result.reason.isprintable()
        assert "|" not in result.reason and len(result.reason) < 300


# -- M20: the real check, on a file that really is too short -------------------------------

class TestRealVerify:
    def test_convert_loss_a_cut_flac_is_noticed_and_kept(self, tmp_path):
        source = make_tone(str(tmp_path / "cut.flac"), rate=44100, bits=16, seconds=4.0)
        whole = os.path.getsize(source)
        with open(source, "r+b") as handle:
            handle.truncate(whole // 2)
        assert ac.probe(source).duration == pytest.approx(4.0), "the header still promises 4 s"
        result = ac.convert_file(source, "wav", ffmpeg=FFMPEG)
        assert result.status == "failed" and "length changed" in result.reason, result
        assert os.listdir(tmp_path) == ["cut.flac"] and os.path.getsize(source) == whole // 2

    def test_convert_loss_verify_names_every_difference(self, tmp_path):
        path = make_tone(str(tmp_path / "t.wav"), rate=44100, bits=16, seconds=1.0)
        same = dict(codec="flac", sample_rate=44100, bits=16, duration=1.0, channels=2)
        assert ac._verify(path, ac.AudioInfo(**same), "wav") is None
        for change, word in (({"duration": 2.0}, "length"), ({"bits": 24}, "bit depth"),
                             ({"sample_rate": 96000}, "sample rate"), ({"is_float": True}, "sample format")):
            assert word in ac._verify(path, ac.AudioInfo(**{**same, **change}), "wav")
        mono = make_tone(str(tmp_path / "mono.wav"), rate=44100, bits=16, seconds=1.0, channels=1)
        assert "channels" in ac._verify(mono, ac.AudioInfo(**same), "wav")
        assert "no readable file" in ac._verify(str(tmp_path / "gone.wav"), ac.AudioInfo(**same), "wav")
