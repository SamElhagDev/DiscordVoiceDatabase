"""Recorder: the PCM sink's loss recovery, DAVE handling, and segment rotation/remux.

The Opus decoder, voice client, database, and ffmpeg are all faked.
"""

import array
import asyncio
import logging
import os
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import pytest
from discord.ext.voice_recv.rtp import FakePacket, SilencePacket

from recording import recorder as rec
from recording.recorder import (
    DECODER_RESET_THRESHOLD,
    FRAME_BYTES,
    MAX_PLC_FRAMES,
    SILENCE_FRAME,
    JITTER_DEPTH,
    UserStream,
    VoiceRecorder,
    _PerUserPCMSink,
    _scale_pcm,
)


def run(coro):
    return asyncio.run(coro)


# ── Fakes ───────────────────────────────────────────────────────────────

class FakeDecoder:
    """Opus decoder stand-in. Real packets decode to b"R", FEC to b"F", PLC to a loud frame.

    Packets listed in *bad* raise; *plc_fails* makes PLC raise too.
    """

    PLC = array.array("h", [1000] * (FRAME_BYTES // 2)).tobytes()
    instances = []

    def __init__(self):
        self.bad = set()
        self.plc_fails = False
        self.fec_fails = False
        FakeDecoder.instances.append(self)

    def decode(self, data, fec=False):
        if data is None:
            if self.plc_fails:
                raise RuntimeError("plc")
            return self.PLC
        if fec:
            if self.fec_fails:
                raise RuntimeError("fec")
            return b"F"
        if data in self.bad:
            raise RuntimeError("corrupt")
        return b"R" + data


@pytest.fixture(autouse=True)
def fake_decoder(monkeypatch):
    FakeDecoder.instances = []
    monkeypatch.setattr(rec.opus_mod, "Decoder", FakeDecoder)
    return FakeDecoder


def _user(uid=1):
    return SimpleNamespace(id=uid, name=f"user{uid}")


def _data(opus=b"x", seq=None, packet=None):
    if packet is None:
        packet = SimpleNamespace() if seq is None else SimpleNamespace(sequence=seq)
    return SimpleNamespace(packet=packet, opus=opus)


def _sink(dave=None, vc_missing=False):
    out = []
    sink = _PerUserPCMSink(lambda user, pcm: out.append(pcm))
    if vc_missing:
        sink._voice_client = None
    else:
        sink._voice_client = SimpleNamespace(_connection=SimpleNamespace(dave_session=dave))
    return sink, out


# ── Helpers ─────────────────────────────────────────────────────────────

def test_scale_pcm_scales_each_sample():
    pcm = array.array("h", [1000, -1000, 0]).tobytes()
    assert array.array("h", _scale_pcm(pcm, 0.5)).tolist() == [500, -500, 0]


def test_user_stream_flushes_its_buffer(tmp_path):
    stream = UserStream(user_id=2, guild_id=1, channel_id=3, base_path=str(tmp_path))
    assert not stream.has_data
    assert stream.flush_to_disk() is None

    stream.write(b"abc")
    path = stream.flush_to_disk()

    assert stream.has_data and stream.elapsed >= 0
    assert path == stream.pcm_path and open(path, "rb").read() == b"abc"
    assert os.path.dirname(path) == os.path.join(str(tmp_path), "1", "2")


# ── Sink: packet routing ────────────────────────────────────────────────

class TestSinkRouting:
    def test_wants_opus(self):
        assert _sink()[0].wants_opus()

    def test_ignores_unknown_user_fake_packets_and_empty_payloads(self):
        sink, out = _sink()
        sink.write(None, _data())
        sink.write(_user(), _data(packet=FakePacket(ssrc=1, sequence=1, timestamp=0)))
        sink.write(_user(), _data(opus=b""))
        assert out == []

    def test_packet_without_sequence_decodes_directly(self):
        sink, out = _sink()
        sink.write(_user(), _data(opus=b"a"))
        assert out == [b"Ra"]

    def test_undecodable_packet_without_sequence_is_dropped(self):
        sink, out = _sink()
        sink._get_decoder(1).bad.add(b"a")
        sink.write(_user(), _data(opus=b"a"))
        assert out == []

    def test_sequenced_packets_wait_in_the_jitter_buffer(self):
        sink, out = _sink()
        for seq in range(JITTER_DEPTH + 1):
            sink.write(_user(), _data(opus=bytes([seq]), seq=seq))
        assert out == [b"R\x00"]

    def test_silence_drains_the_jitter_buffer(self):
        sink, out = _sink()
        sink.write(_user(), _data(opus=b"a", seq=0))
        sink.write(_user(), _data(opus=b"b", seq=1))
        silence = SilencePacket(ssrc=1, timestamp=0)

        sink.write(_user(), _data(packet=silence))
        assert out == [b"Ra", b"Rb"]

        sink.write(_user(), _data(packet=silence))  # nothing left to drain
        sink.write(_user(2), _data(packet=silence))  # no buffer for this user
        assert out == [b"Ra", b"Rb"]

    def test_cleanup_forgets_per_user_state(self):
        sink, _ = _sink()
        sink.write(_user(), _data(opus=b"a", seq=0))
        sink.cleanup()
        assert not sink._jitter and not sink._decoders


# ── Sink: DAVE end-to-end encryption ────────────────────────────────────

class _Dave:
    def __init__(self, passthrough=False, ready=True, fail=False):
        self.passthrough, self.ready, self.fail = passthrough, ready, fail

    def can_passthrough(self, user_id):
        return self.passthrough

    def decrypt(self, user_id, media_type, data):
        if self.fail:
            raise ValueError("UnencryptedWhenPassthroughDisabled")
        return b"d" + data


@pytest.fixture
def davey(monkeypatch):
    monkeypatch.setattr(rec, "_davey", SimpleNamespace(MediaType=SimpleNamespace(audio="audio")))


@pytest.fixture
def long_uptime(monkeypatch):
    """The DAVE log rate limit starts from monotonic 0.0, so on a host booted under a
    minute ago (a fresh CI runner) the first line is suppressed. Pin a later clock."""
    monkeypatch.setattr(rec.time, "monotonic", lambda: 10_000.0)


class TestDave:
    def test_passthrough_leaves_bytes_alone(self, davey):
        sink, out = _sink(_Dave(passthrough=True))
        sink.write(_user(), _data(opus=b"a"))
        assert out == [b"Ra"]

    def test_ready_session_decrypts(self, davey):
        sink, out = _sink(_Dave())
        sink.write(_user(), _data(opus=b"a"))
        assert out == [b"Rda"]

    def test_decrypt_failure_falls_back_to_raw_bytes_and_logs(self, davey, long_uptime, caplog):
        caplog.set_level(logging.DEBUG, logger="discord_bot")
        sink, out = _sink(_Dave(fail=True))
        sink.write(_user(), _data(opus=b"a"))
        sink.write(_user(), _data(opus=b"b"))  # rate-limited: no second log line
        assert out == [b"Ra", b"Rb"]
        assert caplog.text.count("DAVE fallback") == 1
        assert "unencrypted" in caplog.text

    def test_non_unencrypted_errors_are_logged_verbatim(self, davey, long_uptime, caplog):
        caplog.set_level(logging.DEBUG, logger="discord_bot")
        sink, _ = _sink()
        sink._log_dave_fallback(1, ValueError("NoValidCryptorFound"))
        assert "NoValidCryptorFound" in caplog.text

    def test_session_not_ready_drops_the_packet(self, davey):
        sink, out = _sink(_Dave(ready=False))
        sink.write(_user(), _data(opus=b"a"))
        assert out == []

    def test_no_voice_client_means_no_session(self):
        sink, _ = _sink(vc_missing=True)
        assert sink._get_dave_session() is None

    def test_changed_internals_disable_dave_with_one_warning(self, caplog):
        sink, _ = _sink()
        sink._voice_client = SimpleNamespace()  # no _connection attribute
        assert sink._get_dave_session() is None
        assert sink._get_dave_session() is None
        assert caplog.text.count("DAVE session lookup failed") == 1


# ── Sink: loss recovery ─────────────────────────────────────────────────

class TestLossRecovery:
    def test_single_lost_packet_is_recovered_with_fec(self):
        sink, out = _sink()
        sink._process_batch(_user(), [(0, None), (1, b"b")])
        assert out == [b"F", b"Rb"]

    def test_gap_without_fec_uses_plc(self):
        sink, out = _sink()
        sink._get_decoder(1).fec_fails = True
        sink._process_batch(_user(), [(0, None), (1, None), (2, b"c")])
        assert out == [FakeDecoder.PLC, FakeDecoder.PLC, b"Rc"]

    def test_trailing_gap_has_no_fec_source(self):
        sink, out = _sink()
        sink._process_batch(_user(), [(0, b"a"), (1, None)])
        assert out == [b"Ra", FakeDecoder.PLC]

    def test_long_gap_fades_plc_then_pads_silence(self):
        sink, out = _sink()
        gap = MAX_PLC_FRAMES + 5
        sink._process_batch(_user(), [(i, None) for i in range(gap)])

        plc_frames, silence = out[:MAX_PLC_FRAMES], out[MAX_PLC_FRAMES]
        assert plc_frames[0] == FakeDecoder.PLC
        assert array.array("h", plc_frames[-1])[0] < 1000, "last PLC frames fade out"
        assert silence == SILENCE_FRAME * 5

    def test_failing_plc_falls_back_to_silence(self):
        sink, out = _sink()
        sink._get_decoder(1).plc_fails = True
        sink._process_batch(_user(), [(0, None), (1, None)])
        assert out == [SILENCE_FRAME * 2]

    def test_corrupt_packet_is_concealed_with_plc(self, caplog):
        caplog.set_level(logging.DEBUG, logger="discord_bot")
        sink, out = _sink()
        sink._get_decoder(1).bad.add(b"a")
        sink._process_batch(_user(), [(0, b"a")])
        assert out == [FakeDecoder.PLC]
        assert sink._consecutive_failures[1] == 1
        assert "PLC fill" in caplog.text

    def test_corrupt_packet_with_failing_plc_becomes_silence(self):
        sink, out = _sink()
        decoder = sink._get_decoder(1)
        decoder.bad.add(b"a")
        decoder.plc_fails = True
        sink._process_batch(_user(), [(0, b"a")])
        assert out == [SILENCE_FRAME]

    def test_repeated_failures_reset_the_decoder(self, caplog):
        caplog.set_level(logging.DEBUG, logger="discord_bot")
        sink, out = _sink()
        first = sink._get_decoder(1)
        first.bad.add(b"a")
        batch = [(i, b"a") for i in range(DECODER_RESET_THRESHOLD)]

        sink._process_batch(_user(), batch)

        assert sink._decoders[1] is not first
        assert sink._consecutive_failures[1] == 0
        assert out[-1] == SILENCE_FRAME
        assert "decoder reset" in caplog.text

    def test_good_packet_clears_the_failure_count(self):
        sink, _ = _sink()
        sink._get_decoder(1).bad.add(b"a")
        sink._process_batch(_user(), [(0, b"a"), (1, b"b")])
        assert sink._consecutive_failures[1] == 0


# ── VoiceRecorder ───────────────────────────────────────────────────────

class FakeVoiceClient:
    def __init__(self, connected=True, listening=True):
        self.connected = connected
        self.listening = listening
        self.sinks = []
        self.stopped = 0

    def listen(self, sink):
        self.sinks.append(sink)
        self.listening = True

    def is_listening(self):
        return self.listening

    def stop_listening(self):
        self.stopped += 1
        self.listening = False

    def is_connected(self):
        return self.connected


def _recorder(tmp_path, consented=(1,), transcriber=None, segment_duration=60):
    db = AsyncMock()
    db.get_consented_user_ids.return_value = set(consented)
    db.add_completed_segment.return_value = 42
    guild = SimpleNamespace(id=10, name="Guild")
    channel = SimpleNamespace(id=20, name="general")
    return VoiceRecorder(
        bot=None, guild=guild, channel=channel, database=db,
        recordings_path=str(tmp_path), segment_duration_sec=segment_duration,
        transcriber=transcriber,
    )


@pytest.fixture
def fake_remux(monkeypatch):
    """Replace the ffmpeg remux with a copy so the worker sees a real .ogg."""
    calls = []

    def remux(pcm_path, ogg_path):
        calls.append((pcm_path, ogg_path))
        with open(pcm_path, "rb") as src, open(ogg_path, "wb") as dst:
            dst.write(src.read())

    monkeypatch.setattr(VoiceRecorder, "_remux_pcm_to_ogg", staticmethod(remux))
    return calls


class TestVoiceRecorder:
    def test_packets_from_unconsented_users_are_ignored(self, tmp_path):
        r = _recorder(tmp_path)
        r.consented_users = {1}
        r.on_audio_packet(_user(2), b"x")
        r.on_audio_packet(_user(1), b"a")
        r.on_audio_packet(_user(1), b"b")
        assert list(r.user_streams) == [1]
        assert r.user_streams[1].buffer.getvalue() == b"ab"

    def test_seconds_since_last_packet(self, tmp_path):
        r = _recorder(tmp_path)
        assert r.seconds_since_last_packet == 0.0
        r.on_audio_packet(_user(9), b"")
        assert r.seconds_since_last_packet >= 0.0

    def test_full_session_records_remuxes_and_queues_transcription(self, tmp_path, fake_remux):
        transcriber = AsyncMock()
        r = _recorder(tmp_path, transcriber=transcriber)
        vc = FakeVoiceClient()

        async def _go():
            await r.start(vc)
            r.on_audio_packet(_user(1), b"\1" * 100)
            await r.stop()

        run(_go())

        assert len(vc.sinks) == 1 and vc.stopped == 1
        kwargs = r.db.add_completed_segment.await_args.kwargs
        assert kwargs["guild_id"] == 10 and kwargs["user_id"] == 1 and kwargs["file_size"] == 100
        (pcm_path, ogg_path), = fake_remux
        assert not os.path.exists(pcm_path), "PCM is deleted once remuxed"
        r.db.update_segment_file_size.assert_awaited_once_with(42, 100)
        assert {c.args[1] for c in r.db.log_perf.await_args_list} == {"rotate", "remux"}
        transcriber.enqueue.assert_awaited_once()
        assert r.user_streams == {}

    def test_empty_remux_output_is_not_indexed(self, tmp_path, monkeypatch):
        monkeypatch.setattr(VoiceRecorder, "_remux_pcm_to_ogg", staticmethod(lambda p, o: None))
        r = _recorder(tmp_path, transcriber=AsyncMock())

        async def _go():
            await r.start(FakeVoiceClient())
            r.on_audio_packet(_user(1), b"\1")
            await r.stop()

        run(_go())

        r.db.update_segment_file_size.assert_not_awaited()
        r.transcriber.enqueue.assert_not_awaited()

    def test_remux_failure_is_logged_and_the_worker_continues(self, tmp_path, monkeypatch, caplog):
        def broken(pcm, ogg):
            raise RuntimeError("ffmpeg died")

        monkeypatch.setattr(VoiceRecorder, "_remux_pcm_to_ogg", staticmethod(broken))
        r = _recorder(tmp_path)

        async def _go():
            await r.start(FakeVoiceClient())
            r.on_audio_packet(_user(1), b"\1")
            await r.stop()

        run(_go())

        assert "Remux failed" in caplog.text

    def test_stop_tolerates_a_broken_voice_client(self, tmp_path, caplog):
        r = _recorder(tmp_path)
        vc = MagicMock()
        vc.is_listening.side_effect = RuntimeError("gone")

        async def _go():
            await r.start(vc)
            await r.stop()

        run(_go())

        assert "Error stopping recording" in caplog.text

    def test_stop_gives_up_on_a_stuck_remux_queue(self, tmp_path, monkeypatch, caplog):
        r = _recorder(tmp_path)
        real_wait_for = asyncio.wait_for

        async def instant_timeout(aw, timeout):
            if asyncio.iscoroutine(aw):
                aw.close()
            raise asyncio.TimeoutError

        async def _go():
            await r.start(FakeVoiceClient())
            monkeypatch.setattr(asyncio, "wait_for", instant_timeout)
            try:
                await r.stop()
            finally:
                monkeypatch.setattr(asyncio, "wait_for", real_wait_for)

        run(_go())

        assert "did not drain" in caplog.text

    def test_stop_before_start_is_safe(self, tmp_path):
        run(_recorder(tmp_path).stop())

    def test_rotation_swaps_in_a_fresh_stream(self, tmp_path):
        r = _recorder(tmp_path)

        r.consented_users = {1}

        async def _go():
            r.on_audio_packet(_user(1), b"a")
            old = r.user_streams[1]
            await r._rotate_user(1)
            return old

        old = run(_go())

        assert r.user_streams[1] is not old
        assert not r.user_streams[1].has_data
        assert r._remux_queue.qsize() == 1

    def test_rotating_an_idle_user_does_nothing(self, tmp_path):
        r = _recorder(tmp_path)

        async def _go():
            await r._rotate_user(99)
            r.user_streams[5] = UserStream(5, 10, 20, str(tmp_path))
            await r._rotate_user(5, final=True)

        run(_go())

        assert r.user_streams == {}
        r.db.add_completed_segment.assert_not_awaited()

    def test_rotation_loop_rotates_due_streams_and_survives_errors(self, tmp_path, monkeypatch, caplog):
        r = _recorder(tmp_path, segment_duration=0)
        r._running = True
        r.consented_users = {1}
        r.on_audio_packet(_user(1), b"a")
        real_sleep = asyncio.sleep
        ticks = []

        async def fast_sleep(delay):
            ticks.append(delay)
            if len(ticks) == 3:
                r._running = False
            await real_sleep(0)

        monkeypatch.setattr(asyncio, "sleep", fast_sleep)
        r.db.add_completed_segment.side_effect = [RuntimeError("disk full"), 43]

        run(r._rotation_loop())

        assert "Segment rotation failed for user 1" in caplog.text

    def test_rotation_loop_exits_on_cancel(self, tmp_path):
        r = _recorder(tmp_path)
        r._running = True

        async def _go():
            task = asyncio.create_task(r._rotation_loop())
            await asyncio.sleep(0)
            task.cancel()
            await task

        run(_go())

    def test_refresh_consent_reloads_from_the_database(self, tmp_path):
        r = _recorder(tmp_path)
        r.db.get_consented_user_ids.return_value = {1, 2, 3}
        run(r.refresh_consent())
        assert r.consented_users == {1, 2, 3}


class TestPauseResume:
    def test_pause_detaches_the_sink(self, tmp_path):
        r = _recorder(tmp_path)
        r.voice_client = FakeVoiceClient()
        r.pause_listening()
        assert r.voice_client.stopped == 1

    def test_pause_when_not_listening_or_broken(self, tmp_path, caplog):
        r = _recorder(tmp_path)
        r.pause_listening()  # no voice client yet
        r.voice_client = MagicMock()
        r.voice_client.is_listening.side_effect = RuntimeError("bad")
        r.pause_listening()
        assert "could not stop sink" in caplog.text

    def test_resume_attaches_a_fresh_sink(self, tmp_path):
        r = _recorder(tmp_path)
        r._running = True
        r.voice_client = FakeVoiceClient()
        r.resume_listening()
        assert len(r.voice_client.sinks) == 1

    def test_resume_after_stop_is_a_no_op(self, tmp_path):
        r = _recorder(tmp_path)
        r.voice_client = FakeVoiceClient()
        r.resume_listening()
        assert r.voice_client.sinks == []

    def test_resume_while_disconnected_or_broken(self, tmp_path, caplog):
        r = _recorder(tmp_path)
        r._running = True
        r.voice_client = FakeVoiceClient(connected=False)
        r.resume_listening()
        assert "not connected" in caplog.text

        r.voice_client = MagicMock()
        r.voice_client.is_connected.side_effect = RuntimeError("bad")
        r.resume_listening()
        assert "could not re-attach sink" in caplog.text


class TestRemuxCommand:
    def test_builds_an_opus_command(self, monkeypatch):
        seen = []
        monkeypatch.setattr(
            rec.subprocess, "run",
            lambda cmd, capture_output, timeout: seen.append(cmd) or SimpleNamespace(returncode=0, stderr=b""),
        )
        VoiceRecorder._remux_pcm_to_ogg("in.pcm", "out.ogg")
        cmd = seen[0]
        assert cmd[cmd.index("-i") + 1] == "in.pcm" and cmd[-1] == "out.ogg"
        assert "libopus" in cmd

    def test_failure_raises(self, monkeypatch):
        monkeypatch.setattr(
            rec.subprocess, "run",
            lambda cmd, capture_output, timeout: SimpleNamespace(returncode=1, stderr=b"bad input"),
        )
        with pytest.raises(RuntimeError, match="bad input"):
            VoiceRecorder._remux_pcm_to_ogg("in.pcm", "out.ogg")


class TestQuietPaths:
    """Branches taken when debug logging is off, or when there is nothing to do."""

    def test_dave_and_decoder_failures_without_debug_logging(self, davey, caplog):
        caplog.set_level(logging.INFO, logger="discord_bot")
        sink, out = _sink(_Dave(fail=True))
        sink.write(_user(), _data(opus=b"a"))
        sink._get_decoder(1).bad.add(b"z")
        sink._process_batch(_user(), [(i, b"z") for i in range(DECODER_RESET_THRESHOLD)])
        assert out[0] == b"Ra" and out[-1] == SILENCE_FRAME
        assert "DAVE fallback" not in caplog.text and "decoder reset" not in caplog.text

    def test_stream_with_only_empty_writes_produces_no_segment(self, tmp_path):
        r = _recorder(tmp_path)
        r.consented_users = {1}
        r.on_audio_packet(_user(1), b"")
        run(r._rotate_user(1))
        r.db.add_completed_segment.assert_not_awaited()

    def test_rotation_loop_idles_without_streams(self, tmp_path, monkeypatch):
        r = _recorder(tmp_path)
        r._running = True
        real_sleep = asyncio.sleep

        async def fast_sleep(delay):
            r._running = False
            await real_sleep(0)

        monkeypatch.setattr(asyncio, "sleep", fast_sleep)
        run(r._rotation_loop())
        r.db.add_completed_segment.assert_not_awaited()

    def test_remux_of_zero_length_audio_without_transcriber(self, tmp_path, monkeypatch):
        monkeypatch.setattr(VoiceRecorder, "_remux_pcm_to_ogg", staticmethod(lambda p, o: None))
        ogg = tmp_path / "a.ogg"
        ogg.write_bytes(b"opus")
        r = _recorder(tmp_path)

        async def _go():
            await r._remux_queue.put((str(tmp_path / "already-gone.pcm"), str(ogg), 7, 0))
            task = asyncio.create_task(r._remux_worker())
            await r._remux_queue.join()
            task.cancel()
            await task

        run(_go())

        r.db.update_segment_file_size.assert_awaited_once_with(7, 4)
        r.db.log_perf.assert_not_awaited()
