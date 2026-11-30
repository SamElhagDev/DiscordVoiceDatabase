"""Clip retrieval: segment selection, trim maths, and the ffmpeg commands, with ffmpeg faked."""

import asyncio
import os
from datetime import datetime, timezone
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from recording import retriever as retriever_mod
from recording.retriever import MIN_CLIP_SIZE, ClipRetriever

USER = 222
GUILD = 111


def run(coro):
    return asyncio.run(coro)


class FakeFfmpeg:
    """Stands in for subprocess.run: records each command and writes its output file."""

    def __init__(self, output_size=MIN_CLIP_SIZE * 2, returncode=0):
        self.calls = []
        self.output_size = output_size
        self.returncode = returncode

    def __call__(self, cmd, capture_output=True, timeout=None):
        self.calls.append(cmd)
        if self.returncode == 0 and self.output_size is not None:
            with open(cmd[-1], "wb") as f:
                f.write(b"\0" * self.output_size)
        return SimpleNamespace(returncode=self.returncode, stderr=b"boom")


@pytest.fixture
def ffmpeg(monkeypatch):
    fake = FakeFfmpeg()
    monkeypatch.setattr(retriever_mod.subprocess, "run", fake)
    return fake


@pytest.fixture
def clips_dir(tmp_path):
    return tmp_path / "clips"


def _seg(seg_id, start, end, path, transcript=None):
    return (seg_id, GUILD, 1, USER, start, end, str(path), 10, transcript)


def _retriever(clips_dir, segments):
    db = AsyncMock()
    db.get_segments_in_range.return_value = segments
    return ClipRetriever(db, output_path=str(clips_dir))


def _start(ts):
    return datetime.fromtimestamp(ts, tz=timezone.utc)


class TestStartup:
    def test_purges_only_orphaned_clips(self, clips_dir):
        clips_dir.mkdir()
        (clips_dir / "clip_1_x.ogg").write_bytes(b"x")
        (clips_dir / "keep.ogg").write_bytes(b"x")
        (clips_dir / "clip_notes.txt").write_bytes(b"x")
        (clips_dir / "clip_dir.ogg").mkdir()

        ClipRetriever(AsyncMock(), output_path=str(clips_dir))

        assert sorted(os.listdir(clips_dir)) == ["clip_dir.ogg", "clip_notes.txt", "keep.ogg"]

    def test_unreadable_clip_dir_is_ignored(self, clips_dir, monkeypatch):
        r = ClipRetriever(AsyncMock(), output_path=str(clips_dir))

        def broken_listdir(path):
            raise PermissionError(path)

        monkeypatch.setattr(retriever_mod.os, "listdir", broken_listdir)
        r._purge_stale_clips()  # must not raise

    def test_a_clip_that_cannot_be_removed_is_skipped(self, clips_dir, monkeypatch):
        clips_dir.mkdir()
        (clips_dir / "clip_a.ogg").write_bytes(b"x")

        def locked(path):
            raise PermissionError(path)

        monkeypatch.setattr(retriever_mod.os, "remove", locked)
        ClipRetriever(AsyncMock(), output_path=str(clips_dir))

        assert (clips_dir / "clip_a.ogg").exists()


class TestRetrieveClip:
    def test_no_segments_in_the_database(self, clips_dir, ffmpeg):
        r = _retriever(clips_dir, [])

        assert run(r.retrieve_clip(USER, _start(1000), 1, guild_id=GUILD)) is None
        assert ffmpeg.calls == []

    def test_segments_without_files_on_disk(self, clips_dir, ffmpeg, tmp_path):
        r = _retriever(clips_dir, [_seg(1, 1000, 1060, tmp_path / "gone.ogg")])

        assert run(r.retrieve_clip(USER, _start(1000), 1)) is None
        assert ffmpeg.calls == []

    def test_single_segment_is_trimmed_from_the_requested_time(self, clips_dir, ffmpeg, tmp_path):
        ogg = tmp_path / "a.ogg"
        ogg.write_bytes(b"x")
        r = _retriever(clips_dir, [_seg(1, 1000, 1120, ogg)])

        out = run(r.retrieve_clip(USER, _start(1030), 1, guild_id=GUILD))

        assert out is not None and os.path.basename(out).startswith("clip_222_")
        cmd = ffmpeg.calls[0]
        assert cmd[cmd.index("-i") + 1] == str(ogg)
        assert cmd[cmd.index("-ss") + 1] == "30.0"
        assert cmd[cmd.index("-t") + 1] == "60"
        assert "s16le" not in cmd

    def test_missing_ogg_falls_back_to_its_pcm(self, clips_dir, ffmpeg, tmp_path):
        pcm = tmp_path / "a.pcm"
        pcm.write_bytes(b"x")
        r = _retriever(clips_dir, [_seg(1, 1000, 1060, tmp_path / "a.ogg")])

        assert run(r.retrieve_clip(USER, _start(1000), 1)) is not None
        cmd = ffmpeg.calls[0]
        assert "s16le" in cmd
        assert cmd[cmd.index("-i") + 1] == str(pcm)

    def test_multiple_segments_are_crossfaded_together(self, clips_dir, ffmpeg, tmp_path):
        files = []
        for i in range(3):
            f = tmp_path / f"{i}.ogg"
            f.write_bytes(b"x")
            files.append(f)
        segs = [_seg(i, 1000 + 60 * i, 1060 + 60 * i, f) for i, f in enumerate(files)]
        r = _retriever(clips_dir, segs)

        assert run(r.retrieve_clip(USER, _start(1000), 3)) is not None
        cmd = ffmpeg.calls[0]
        assert cmd.count("-i") == 3
        graph = cmd[cmd.index("-filter_complex") + 1]
        assert graph.count("acrossfade") == 2

    def test_pcm_inputs_are_normalised_then_cleaned_up(self, clips_dir, ffmpeg, tmp_path):
        ogg = tmp_path / "0.ogg"
        ogg.write_bytes(b"x")
        pcm = tmp_path / "1.pcm"
        pcm.write_bytes(b"x")
        segs = [_seg(0, 1000, 1060, ogg), _seg(1, 1060, 1120, tmp_path / "1.ogg")]
        r = _retriever(clips_dir, segs)

        assert run(r.retrieve_clip(USER, _start(1000), 2)) is not None
        normalise, concat = ffmpeg.calls
        tmp_ogg = normalise[-1]
        assert "_tmp_" in tmp_ogg and tmp_ogg in concat
        assert not os.path.exists(tmp_ogg), "temporary OGG must be removed"

    def test_anchor_drops_earlier_segments_and_uses_the_offset(self, clips_dir, ffmpeg, tmp_path):
        early = tmp_path / "early.ogg"
        anchor_file = tmp_path / "anchor.ogg"
        early.write_bytes(b"x")
        anchor_file.write_bytes(b"x")
        anchor = _seg(2, 1060, 1180, anchor_file)
        r = _retriever(clips_dir, [_seg(1, 1000, 1070, early), anchor])

        out = run(r.retrieve_clip(USER, _start(1060), 1, anchor_seg=anchor, offset_sec=30))

        assert out is not None
        kwargs = r.db.get_segments_in_range.await_args.kwargs
        assert kwargs["start_ts"] == 1060 and kwargs["end_ts"] == 1060 + 30 + 60
        cmd = ffmpeg.calls[0]
        assert cmd[cmd.index("-i") + 1] == str(anchor_file)
        assert cmd[cmd.index("-ss") + 1] == "30"

    def test_offset_past_the_audio_resets_to_the_start(self, clips_dir, ffmpeg, tmp_path):
        ogg = tmp_path / "a.ogg"
        ogg.write_bytes(b"x")
        anchor = _seg(1, 1000, 1060, ogg)
        r = _retriever(clips_dir, [anchor])

        run(r.retrieve_clip(USER, _start(1000), 1, anchor_seg=anchor, offset_sec=600))

        cmd = ffmpeg.calls[0]
        assert cmd[cmd.index("-ss") + 1] == "0.0"

    def test_ongoing_segment_uses_the_window_end(self, clips_dir, ffmpeg, tmp_path):
        ogg = tmp_path / "a.ogg"
        ogg.write_bytes(b"x")
        r = _retriever(clips_dir, [_seg(1, 1000, None, ogg)])

        assert run(r.retrieve_clip(USER, _start(1000), 1)) is not None

    def test_near_empty_output_is_discarded(self, clips_dir, ffmpeg, tmp_path):
        ffmpeg.output_size = 100
        ogg = tmp_path / "a.ogg"
        ogg.write_bytes(b"x")
        r = _retriever(clips_dir, [_seg(1, 1000, 1060, ogg)])

        assert run(r.retrieve_clip(USER, _start(1000), 1)) is None
        assert os.listdir(clips_dir) == []

    def test_near_empty_output_that_cannot_be_removed(self, clips_dir, ffmpeg, tmp_path, monkeypatch):
        ffmpeg.output_size = 100
        ogg = tmp_path / "a.ogg"
        ogg.write_bytes(b"x")
        r = _retriever(clips_dir, [_seg(1, 1000, 1060, ogg)])

        def locked(path):
            raise PermissionError(path)

        monkeypatch.setattr(retriever_mod.os, "remove", locked)
        assert run(r.retrieve_clip(USER, _start(1000), 1)) is None

    def test_ffmpeg_writing_nothing_returns_none(self, clips_dir, ffmpeg, tmp_path):
        ffmpeg.output_size = None
        ogg = tmp_path / "a.ogg"
        ogg.write_bytes(b"x")
        r = _retriever(clips_dir, [_seg(1, 1000, 1060, ogg)])

        assert run(r.retrieve_clip(USER, _start(1000), 1)) is None


class TestFfmpegFailures:
    def test_trim_failure_raises_with_stderr(self, ffmpeg, tmp_path):
        ffmpeg.returncode = 1
        with pytest.raises(RuntimeError, match="trim failed: boom"):
            ClipRetriever._trim_single("in.ogg", str(tmp_path / "out.ogg"), 0, 60)

    def test_concat_failure_raises(self, ffmpeg, tmp_path):
        ffmpeg.returncode = 1
        with pytest.raises(RuntimeError, match="concat failed"):
            ClipRetriever._concat_and_trim(["a.ogg", "b.ogg"], str(tmp_path / "out.ogg"), 0, 60)

    def test_pcm_normalise_failure_raises(self, ffmpeg, tmp_path):
        ffmpeg.returncode = 1
        with pytest.raises(RuntimeError, match="pcm→ogg failed"):
            ClipRetriever._concat_and_trim([str(tmp_path / "a.pcm"), "b.ogg"], str(tmp_path / "out.ogg"), 0, 60)

    def test_temp_file_already_gone_is_tolerated(self, monkeypatch, tmp_path):
        calls = []

        def fake_run(cmd, capture_output=True, timeout=None):
            calls.append(cmd)  # writes nothing, so the temp file never exists
            return SimpleNamespace(returncode=0, stderr=b"")

        monkeypatch.setattr(retriever_mod.subprocess, "run", fake_run)
        ClipRetriever._concat_and_trim([str(tmp_path / "a.pcm"), "b.ogg"], str(tmp_path / "out.ogg"), 0, 60)

        assert len(calls) == 2
