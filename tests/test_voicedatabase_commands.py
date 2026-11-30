"""VoiceDatabase cog: lifecycle, checks, voice connection, playback, and every command."""

import asyncio
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import discord
import pytest
from discord.ext import commands

from cogs import voicedatabase as vdb
from cogs.voicedatabase import VoiceDatabase
from voice_fakes import (
    GUILD, INVOKER, T0, TARGET, FakeVC, fake_recorder, make_channel, make_ctx,
    make_guild, member, run, seg, sent_embed, target_user,
)


@pytest.fixture(autouse=True)
def fast_sleep(monkeypatch):
    """The cog waits seconds for Discord between voice steps; tests don't."""
    real_sleep = asyncio.sleep

    async def _sleep(delay, *args, **kwargs):
        await real_sleep(0)

    monkeypatch.setattr(asyncio, "sleep", _sleep)


@pytest.fixture(autouse=True)
def fake_audio(monkeypatch):
    monkeypatch.setattr(discord, "FFmpegPCMAudio", lambda path: SimpleNamespace(kind="chime", path=path))
    monkeypatch.setattr(discord, "FFmpegOpusAudio", lambda path: SimpleNamespace(kind="clip", path=path))


@pytest.fixture
def cog():
    bot = MagicMock()
    bot.database = AsyncMock()
    bot.required_role_id = None
    c = VoiceDatabase(bot)
    c.retriever = AsyncMock()
    c.transcriber = AsyncMock()
    return c


@pytest.fixture
def recorder_cls(monkeypatch):
    """Replace VoiceRecorder so starting a recording needs no voice connection."""
    made = []

    def factory(**kwargs):
        r = fake_recorder(channel=kwargs["channel"])
        r.kwargs = kwargs
        made.append(r)
        return r

    monkeypatch.setattr(vdb, "VoiceRecorder", factory)
    return made


def _settings(**overrides):
    base = {"primary_channel_id": None, "segment_duration_sec": 60, "retention_days": 7, "enabled": True}
    base.update(overrides)
    return base


# ── Chimes ──────────────────────────────────────────────────────────────

class TestChime:
    def test_plays_and_waits_for_completion(self):
        vc = FakeVC()
        run(vdb._play_chime(vc, vdb.CHIME_START))
        assert len(vc.played) == 1

    def test_playback_error_is_only_logged(self):
        vc = FakeVC(error=RuntimeError("bad wav"))
        run(vdb._play_chime(vc, vdb.CHIME_START))
        assert len(vc.played) == 1

    @pytest.mark.parametrize("vc, path", [
        (None, vdb.CHIME_START),
        (FakeVC(connected=False), vdb.CHIME_START),
        (FakeVC(), "/no/such/chime.wav"),
        (FakeVC(playing=True), vdb.CHIME_START),
    ])
    def test_skipped_when_it_cannot_or_should_not_play(self, vc, path):
        run(vdb._play_chime(vc, path))
        assert vc is None or vc.played == []

    def test_timeout_stops_the_chime(self, monkeypatch):
        vc = FakeVC(finish=False)

        async def instant_timeout(aw, timeout):
            aw.close()
            raise asyncio.TimeoutError

        monkeypatch.setattr(asyncio, "wait_for", instant_timeout)
        run(vdb._play_chime(vc, vdb.CHIME_START))
        assert vc.stops == 1

    def test_timeout_after_it_already_stopped(self, monkeypatch):
        vc = FakeVC(finish=False)

        async def instant_timeout(aw, timeout):
            aw.close()
            vc.playing = False
            raise asyncio.TimeoutError

        monkeypatch.setattr(asyncio, "wait_for", instant_timeout)
        run(vdb._play_chime(vc, vdb.CHIME_START))
        assert vc.stops == 0

    def test_play_failure_is_swallowed(self):
        run(vdb._play_chime(FakeVC(play_raises=RuntimeError("ffmpeg")), vdb.CHIME_START))


# ── Lifecycle and checks ────────────────────────────────────────────────

class TestLifecycle:
    def test_load_starts_services_and_unload_stops_them(self, cog, monkeypatch, tmp_path):
        cog.bot.wait_until_ready = AsyncMock()
        cog.bot.guilds = []
        monkeypatch.setattr(vdb, "CLIPS_PATH", str(tmp_path / "clips"))
        cleanup = MagicMock()
        transcriber = MagicMock()
        monkeypatch.setattr(vdb, "SegmentCleanup", MagicMock(return_value=cleanup))
        monkeypatch.setattr(vdb, "Transcriber", MagicMock(return_value=transcriber))
        recorder = fake_recorder()

        async def _go():
            await cog.cog_load()
            assert cog.auto_rejoin_loop.is_running()
            cog.recorders[GUILD] = recorder
            await cog.cog_unload()

        run(_go())

        cleanup.start.assert_called_once()
        transcriber.start.assert_called_once()
        cleanup.stop.assert_called_once()
        transcriber.stop.assert_called_once()
        recorder.stop.assert_awaited_once()
        assert cog.recorders == {}

    def test_unload_before_load(self, cog):
        cog.cleanup = cog.transcriber = None
        cog.recorders[GUILD] = None
        run(cog.cog_unload())

    def test_locks_are_created_once_per_guild(self, cog):
        assert cog._guild_lock(1) is cog._guild_lock(1)
        assert cog._guild_lock(1) is not cog._playback_lock(1)

    def test_setup_registers_the_cog(self):
        bot = MagicMock()
        bot.add_cog = AsyncMock()
        run(vdb.setup(bot))
        assert isinstance(bot.add_cog.await_args.args[0], VoiceDatabase)


class TestCogCheck:
    def test_dm_is_rejected(self, cog):
        ctx = make_ctx()
        ctx.guild = None
        assert run(cog.cog_check(ctx)) is False
        assert "only be used in a server" in ctx.send.await_args.args[0]

    def test_no_role_required(self, cog):
        assert run(cog.cog_check(make_ctx())) is True

    def test_required_role_missing_and_present(self, cog):
        cog.bot.required_role_id = 77
        ctx = make_ctx()
        assert run(cog.cog_check(ctx)) is False
        assert "required role" in ctx.send.await_args.args[0]

        ctx.author.roles = [SimpleNamespace(id=77)]
        assert run(cog.cog_check(ctx)) is True

    def test_check_failures_are_suppressed_and_others_raised(self, cog):
        run(cog.cog_command_error(make_ctx(), commands.CheckFailure()))
        with pytest.raises(ValueError):
            run(cog.cog_command_error(make_ctx(), ValueError("x")))


# ── Voice connection ────────────────────────────────────────────────────

class TestConnectVoice:
    def _channel(self, guild):
        ch = make_channel()
        ch.guild = guild
        return ch

    def test_connects_first_try(self, cog):
        ch = self._channel(make_guild())
        vc = FakeVC()
        ch.connect.return_value = vc
        assert run(cog._connect_voice(ch)) is vc

    def test_stale_session_is_cleared_first(self, cog):
        old = FakeVC()
        ch = self._channel(make_guild(voice_client=old))
        ch.connect.return_value = FakeVC()
        run(cog._connect_voice(ch))
        old.disconnect.assert_awaited_once_with(force=False)

    def test_stale_session_that_hangs_is_forced(self, cog):
        old = FakeVC()
        old.disconnect = AsyncMock(side_effect=[asyncio.TimeoutError, None])
        ch = self._channel(make_guild(voice_client=old))
        ch.connect.return_value = FakeVC()
        run(cog._connect_voice(ch))
        assert old.disconnect.await_args_list[-1].kwargs == {"force": True}

    def test_half_open_connection_is_retried(self, cog):
        ch = self._channel(make_guild())
        dead, good = FakeVC(connected=False), FakeVC()
        ch.connect.side_effect = [dead, good]
        assert run(cog._connect_voice(ch)) is good
        dead.disconnect.assert_awaited_once_with(force=True)

    def test_gives_up_after_three_failures(self, cog):
        ch = self._channel(make_guild())
        ch.connect.side_effect = [discord.ClientException("x"), asyncio.TimeoutError(), discord.ClientException("y")]
        assert run(cog._connect_voice(ch)) is None
        assert ch.connect.await_count == 3

    def test_three_half_open_connections_return_none(self, cog):
        ch = self._channel(make_guild())
        ch.connect.side_effect = [FakeVC(connected=False) for _ in range(3)]
        assert run(cog._connect_voice(ch)) is None


# ── Playback ────────────────────────────────────────────────────────────

class TestPlayback:
    def _clip(self, tmp_path):
        path = tmp_path / "clip_x.ogg"
        path.write_bytes(b"x")
        return path

    def test_joins_plays_cleans_up_and_leaves(self, cog, tmp_path):
        clip = self._clip(tmp_path)
        vc = FakeVC()
        channel = make_channel()
        channel.connect.return_value = vc
        guild = make_guild()

        assert run(cog._play_audio_in_voice(guild, channel, str(clip))) is None
        assert len(vc.played) == 3, "start chime, clip, end chime"
        assert not clip.exists()
        vc.disconnect.assert_awaited_once()

    def test_reuses_and_moves_an_idle_connection(self, cog, tmp_path):
        vc = FakeVC(channel=make_channel("other"), playing=True)
        target = make_channel()
        assert run(cog._play_audio_in_voice(make_guild(voice_client=vc), target, str(self._clip(tmp_path)))) is None
        vc.move_to.assert_awaited_once_with(target)
        assert vc.stops == 1, "a clip already playing is stopped first"
        vc.disconnect.assert_not_awaited()

    def test_already_in_the_channel_does_not_move(self, cog, tmp_path):
        target = make_channel()
        vc = FakeVC(channel=target)
        run(cog._play_audio_in_voice(make_guild(voice_client=vc), target, str(self._clip(tmp_path))))
        vc.move_to.assert_not_awaited()

    def test_while_recording_pauses_and_resumes_the_recorder(self, cog, tmp_path):
        recorder = fake_recorder()
        cog.recorders[GUILD] = recorder
        vc = FakeVC(channel=make_channel("recording"))
        run(cog._play_audio_in_voice(make_guild(voice_client=vc), make_channel(), str(self._clip(tmp_path))))
        recorder.pause_listening.assert_called_once()
        recorder.resume_listening.assert_called_once()
        vc.move_to.assert_not_awaited()

    def test_recording_without_a_connection_is_an_error(self, cog, tmp_path):
        cog.recorders[GUILD] = fake_recorder()
        clip = self._clip(tmp_path)
        error = run(cog._play_audio_in_voice(make_guild(), make_channel(), str(clip)))
        assert "lost its voice connection" in error
        assert not clip.exists()

    def test_connect_failure_is_reported(self, cog, tmp_path):
        channel = make_channel()
        channel.connect.side_effect = discord.ClientException("no perms")
        error = run(cog._play_audio_in_voice(make_guild(), channel, str(self._clip(tmp_path))))
        assert error == "Failed to connect to voice: no perms"

    def test_play_failure_resumes_recording(self, cog, tmp_path):
        recorder = fake_recorder()
        cog.recorders[GUILD] = recorder
        vc = FakeVC(play_raises=RuntimeError("bad source"))
        error = run(cog._play_audio_in_voice(make_guild(voice_client=vc), make_channel(), str(self._clip(tmp_path))))
        assert error == "Failed to start playback: `bad source`"
        recorder.resume_listening.assert_called_once()

    def test_play_failure_without_recorder(self, cog, tmp_path):
        vc = FakeVC(play_raises=RuntimeError("bad source"))
        error = run(cog._play_audio_in_voice(make_guild(voice_client=vc), make_channel(), str(self._clip(tmp_path))))
        assert "Failed to start playback" in error

    def test_playback_error_is_returned(self, cog, tmp_path):
        vc = FakeVC(error=RuntimeError("stream died"))
        error = run(cog._play_audio_in_voice(make_guild(voice_client=vc), make_channel(), str(self._clip(tmp_path))))
        assert error == "Playback failed: `stream died`"

    def test_playback_that_never_ends_times_out(self, cog, tmp_path):
        vc = FakeVC(finish="chimes")
        guild = make_guild(voice_client=vc)
        error = run(cog._play_audio_in_voice(guild, make_channel(), str(self._clip(tmp_path)), timeout=0.01))
        assert error is None
        assert vc.stops >= 1

    def test_timeout_after_playback_already_stopped(self, cog, tmp_path, monkeypatch):
        vc = FakeVC(finish="chimes")
        real_wait_for = asyncio.wait_for

        async def stop_then_timeout(aw, timeout):
            if timeout == 0.01:
                aw.close()
                vc.playing = False
                raise asyncio.TimeoutError
            return await real_wait_for(aw, timeout)

        monkeypatch.setattr(asyncio, "wait_for", stop_then_timeout)
        run(cog._play_audio_in_voice(make_guild(voice_client=vc), make_channel(), str(self._clip(tmp_path)), timeout=0.01))
        assert vc.stops == 0

    def test_cleanup_file_ignores_missing_files(self, tmp_path):
        VoiceDatabase._cleanup_file(str(tmp_path / "nope"))


class TestDeliverClip:
    def test_uploads_and_deletes(self, cog, tmp_path, monkeypatch):
        clip = tmp_path / "clip.ogg"
        clip.write_bytes(b"x" * 10)
        monkeypatch.setattr(discord, "File", MagicMock(return_value="file"))
        interaction = MagicMock()
        interaction.followup.send = AsyncMock()
        embed = discord.Embed(title="t")

        run(cog._deliver_clip_file(interaction, str(clip), embed))

        assert interaction.followup.send.await_args.kwargs == {"embed": embed, "file": "file"}
        assert not clip.exists()

    def test_oversized_clip_is_refused(self, cog, tmp_path, monkeypatch):
        clip = tmp_path / "clip.ogg"
        clip.write_bytes(b"x" * 10)
        monkeypatch.setattr(vdb, "MAX_UPLOAD_BYTES", 5)
        interaction = MagicMock()
        interaction.followup.send = AsyncMock()

        run(cog._deliver_clip_file(interaction, str(clip), discord.Embed()))

        assert "too large" in sent_embed(interaction.followup.send).description
        assert not clip.exists()


# ── Participation ───────────────────────────────────────────────────────

class TestParticipation:
    def test_join_new_refreshes_an_active_recorder(self, cog):
        cog.bot.database.register_user.return_value = True
        recorder = fake_recorder()
        cog.recorders[GUILD] = recorder
        ctx = make_ctx()
        run(cog.register_user.callback(cog, ctx))
        assert "has opted in" in sent_embed(ctx.send).description
        recorder.refresh_consent.assert_awaited_once()

    def test_join_new_without_recorder(self, cog):
        cog.bot.database.register_user.return_value = True
        ctx = make_ctx()
        run(cog.register_user.callback(cog, ctx))
        assert "has opted in" in sent_embed(ctx.send).description

    def test_join_twice(self, cog):
        cog.bot.database.register_user.return_value = False
        ctx = make_ctx()
        run(cog.register_user.callback(cog, ctx))
        assert "already opted in" in sent_embed(ctx.send).description

    def test_leave_refreshes_an_active_recorder(self, cog):
        cog.bot.database.unregister_user.return_value = True
        recorder = fake_recorder()
        cog.recorders[GUILD] = recorder
        ctx = make_ctx()
        run(cog.unregister_user.callback(cog, ctx))
        assert "opted out" in sent_embed(ctx.send).description
        recorder.refresh_consent.assert_awaited_once()

    def test_leave_without_recorder(self, cog):
        cog.bot.database.unregister_user.return_value = True
        ctx = make_ctx()
        run(cog.unregister_user.callback(cog, ctx))
        assert "opted out" in sent_embed(ctx.send).description

    def test_leave_when_not_registered(self, cog):
        cog.bot.database.unregister_user.return_value = False
        ctx = make_ctx()
        run(cog.unregister_user.callback(cog, ctx))
        assert "was not opted in" in sent_embed(ctx.send).description

    def test_participants_lists_members_and_departed_users(self, cog):
        cog.bot.database.get_participants.return_value = [(1, "alice", "2026-01-01"), (2, "gone", "2026-01-02")]
        ctx = make_ctx(guild=make_guild(members={1: member(1)}))
        run(cog.list_participants.callback(cog, ctx))
        embed = sent_embed(ctx.send)
        assert "<@1>" in embed.description and "gone (ID: 2)" in embed.description
        assert embed.footer.text == "2 user(s) opted in"

    def test_no_participants(self, cog):
        cog.bot.database.get_participants.return_value = []
        ctx = make_ctx()
        run(cog.list_participants.callback(cog, ctx))
        assert "No users" in sent_embed(ctx.send).description


# ── Recording control ───────────────────────────────────────────────────

class TestRecordCommands:
    def test_record_joins_the_invokers_channel(self, cog, recorder_cls):
        channel = make_channel("voice")
        ctx = make_ctx(author=member(INVOKER, voice_channel=channel))
        cog.bot.database.get_settings.return_value = _settings(segment_duration_sec=30)
        cog._connect_voice = AsyncMock(return_value=FakeVC())

        run(cog.start_recording.callback(cog, ctx))

        (recorder,) = recorder_cls
        assert recorder.kwargs["channel"] is channel and recorder.kwargs["segment_duration_sec"] == 30
        assert cog.recorders[GUILD] is recorder
        assert "Recording started in **voice**" in sent_embed(ctx.send).description

    def test_record_falls_back_to_the_primary_channel(self, cog, recorder_cls):
        primary = make_channel("primary")
        ctx = make_ctx()
        ctx.guild.get_channel.return_value = primary
        cog.bot.database.get_settings.return_value = _settings(primary_channel_id=9)
        cog._connect_voice = AsyncMock(return_value=FakeVC())

        run(cog.start_recording.callback(cog, ctx))

        assert recorder_cls[0].kwargs["channel"] is primary

    def test_record_with_nowhere_to_go(self, cog):
        ctx = make_ctx()
        cog.bot.database.get_settings.return_value = _settings()
        run(cog.start_recording.callback(cog, ctx))
        assert "Join a voice channel first" in sent_embed(ctx.send).description

    def test_record_when_already_recording(self, cog):
        cog.recorders[GUILD] = fake_recorder()
        ctx = make_ctx()
        run(cog.start_recording.callback(cog, ctx))
        assert "Already recording" in sent_embed(ctx.send).description

    def test_record_connect_failure(self, cog):
        ctx = make_ctx(author=member(INVOKER, voice_channel=make_channel()))
        cog.bot.database.get_settings.return_value = _settings()
        cog._connect_voice = AsyncMock(return_value=None)
        run(cog.start_recording.callback(cog, ctx))
        assert "Failed to connect" in sent_embed(ctx.send).description
        assert cog.recorders == {}

    def test_stoprecord_stops_and_disconnects(self, cog):
        recorder = fake_recorder()
        cog.recorders[GUILD] = recorder
        vc = FakeVC()
        ctx = make_ctx(guild=make_guild(voice_client=vc))
        run(cog.stop_recording.callback(cog, ctx))
        recorder.stop.assert_awaited_once()
        vc.disconnect.assert_awaited_once_with(force=True)
        assert "Recording stopped" in sent_embed(ctx.send).description

    def test_stoprecord_without_voice_client(self, cog):
        cog.recorders[GUILD] = fake_recorder()
        ctx = make_ctx()
        run(cog.stop_recording.callback(cog, ctx))
        assert "Recording stopped" in sent_embed(ctx.send).description

    def test_stoprecord_when_idle(self, cog):
        ctx = make_ctx()
        run(cog.stop_recording.callback(cog, ctx))
        assert "Not currently recording" in sent_embed(ctx.send).description


# ── Clip menus ──────────────────────────────────────────────────────────

class TestClipMenus:
    @pytest.mark.parametrize("command, mode", [
        ("retrieve_clip", "download"), ("list_clips", "play"), ("list_text", "text"),
    ])
    def test_browse_commands_open_a_menu(self, cog, command, mode):
        cog.bot.database.get_segments_in_range.return_value = [
            seg(1, transcript="hi"), seg(2, start=T0 + 100, end=T0 + 160, transcript="Blank"),
        ]
        ctx = make_ctx()
        run(getattr(cog, command).callback(cog, ctx, target_user(), "2026-01-15"))
        kwargs = ctx.send.await_args.kwargs
        assert kwargs["view"].mode == mode
        assert [s[0] for s in kwargs["view"].segments] == [1], "Blank segments are hidden"

    @pytest.mark.parametrize("command, mode", [
        ("search_clips", "play"), ("search_text", "text"), ("search_clips_download", "download"),
    ])
    def test_search_commands_open_a_menu(self, cog, command, mode):
        cog.bot.database.search_segments_by_transcript.return_value = [seg(1, transcript="hello")]
        ctx = make_ctx()
        run(getattr(cog, command).callback(cog, ctx, target_user(), "2026-01-15", None, query="hello"))
        view = ctx.send.await_args.kwargs["view"]
        assert view.mode == mode and view.date == '2026-01-15 — "hello"'
        assert cog.bot.database.search_segments_by_transcript.await_args.kwargs["query"] == "hello"

    def test_invalid_date(self, cog):
        ctx = make_ctx()
        run(cog.list_clips.callback(cog, ctx, target_user(), "nope"))
        assert "Invalid date format" in sent_embed(ctx.send).description

    def test_search_without_a_query(self, cog):
        ctx = make_ctx()
        run(cog.search_clips.callback(cog, ctx, target_user(), "2026-01-15", None, query=""))
        assert "provide a search query" in sent_embed(ctx.send).description

    def test_search_with_no_results(self, cog):
        cog.bot.database.search_segments_by_transcript.return_value = []
        ctx = make_ctx()
        ctx.command = SimpleNamespace(qualified_name="search")
        run(cog.search_clips.callback(cog, ctx, target_user(), "2026-01-15", None, query="xyz"))
        assert 'No results for **"xyz"**' in sent_embed(ctx.send).description

    def test_listing_with_no_voice_activity(self, cog):
        cog.bot.database.get_segments_in_range.return_value = [seg(1, transcript="Blank")]
        ctx = make_ctx()
        run(cog.list_clips.callback(cog, ctx, target_user(), "2026-01-15"))
        assert "No recordings with voice activity" in sent_embed(ctx.send).description

    def test_filter_blank_segments_keeps_short_rows(self):
        rows = [(1, 2, 3), seg(2, transcript="Blank"), seg(3, transcript="ok")]
        assert [r[0] for r in VoiceDatabase._filter_blank_segments(rows)] == [1, 3]


class TestFavoritesCommands:
    @pytest.mark.parametrize("command, mode", [("favorites_clip", "download"), ("favorites_play", "play")])
    def test_opens_the_favorites_menu(self, cog, command, mode):
        cog.bot.database.get_favorites.return_value = [(1, 10, TARGET, 0, 2, "label", T0)]
        ctx = make_ctx()
        run(getattr(cog, command).callback(cog, ctx))
        view = ctx.send.await_args.kwargs["view"]
        assert view.mode == mode and view.message is ctx.send.return_value

    def test_no_favorites_yet(self, cog):
        cog.bot.database.get_favorites.return_value = []
        ctx = make_ctx()
        run(cog.favorites_clip.callback(cog, ctx))
        assert "no favorites yet" in sent_embed(ctx.send).description


# ── /playclip and /stop ─────────────────────────────────────────────────

class TestPlayClip:
    def _ctx_in_voice(self):
        return make_ctx(author=member(INVOKER, voice_channel=make_channel()))

    def test_plays_a_clip_in_the_invokers_channel(self, cog):
        cog.bot.database.is_user_registered.return_value = True
        cog.retriever.retrieve_clip.return_value = "/clips/c.ogg"
        cog._play_audio_in_voice = AsyncMock(return_value=None)
        ctx = self._ctx_in_voice()

        run(cog.play_clip.callback(cog, ctx, target_user(), "2026-01-15T12:00:00", 5))

        kwargs = cog.retriever.retrieve_clip.await_args.kwargs
        assert kwargs["duration_minutes"] == 5
        assert kwargs["start_time"].utcoffset().total_seconds() == -5 * 3600, "bare times are Eastern"
        assert "Playing clip" in sent_embed(ctx.send).description

    def test_explicit_offset_is_honoured_and_errors_reported(self, cog):
        cog.bot.database.is_user_registered.return_value = True
        cog.retriever.retrieve_clip.return_value = "/clips/c.ogg"
        cog._play_audio_in_voice = AsyncMock(return_value="Playback failed: `x`")
        recorder = fake_recorder()
        cog.recorders[GUILD] = recorder
        ctx = make_ctx()

        run(cog.play_clip.callback(cog, ctx, target_user(), "2026-01-15T17:00:00+00:00", 5))

        assert cog._play_audio_in_voice.await_args.args[1] is recorder.channel
        assert cog.retriever.retrieve_clip.await_args.kwargs["start_time"].hour == 12
        assert sent_embed(ctx.send).description == "Playback failed: `x`"

    def test_unregistered_user(self, cog):
        cog.bot.database.is_user_registered.return_value = False
        ctx = make_ctx()
        run(cog.play_clip.callback(cog, ctx, target_user(), "2026-01-15T12:00:00", 5))
        assert "not opted in" in sent_embed(ctx.send).description

    def test_bad_timestamp(self, cog):
        cog.bot.database.is_user_registered.return_value = True
        ctx = make_ctx()
        run(cog.play_clip.callback(cog, ctx, target_user(), "noon", 5))
        assert "Invalid timestamp" in sent_embed(ctx.send).description

    @pytest.mark.parametrize("minutes", [0, 61])
    def test_duration_out_of_range(self, cog, minutes):
        cog.bot.database.is_user_registered.return_value = True
        ctx = make_ctx()
        run(cog.play_clip.callback(cog, ctx, target_user(), "2026-01-15T12:00:00", minutes))
        assert "between 1 and 60" in sent_embed(ctx.send).description

    def test_no_voice_channel(self, cog):
        cog.bot.database.is_user_registered.return_value = True
        ctx = make_ctx()
        run(cog.play_clip.callback(cog, ctx, target_user(), "2026-01-15T12:00:00", 5))
        assert "Join a voice channel first" in sent_embed(ctx.send).description

    def test_no_audio(self, cog):
        cog.bot.database.is_user_registered.return_value = True
        cog.retriever.retrieve_clip.return_value = None
        ctx = self._ctx_in_voice()
        run(cog.play_clip.callback(cog, ctx, target_user(), "2026-01-15T12:00:00", 5))
        assert "No recorded audio" in sent_embed(ctx.send).description

    def test_stop_playing(self, cog):
        vc = FakeVC(playing=True)
        ctx = make_ctx(guild=make_guild(voice_client=vc))
        run(cog.stop_playback.callback(cog, ctx))
        assert vc.stops == 1
        assert sent_embed(ctx.send).description == "Playback stopped."

    @pytest.mark.parametrize("vc", [None, FakeVC(playing=False)])
    def test_stop_with_nothing_playing(self, cog, vc):
        ctx = make_ctx(guild=make_guild(voice_client=vc))
        run(cog.stop_playback.callback(cog, ctx))
        assert "Nothing is currently playing" in sent_embed(ctx.send).description


# ── /transcribe ─────────────────────────────────────────────────────────

class TestTranscribeBackfill:
    def test_backfills_with_progress_updates(self, cog, tmp_path, monkeypatch):
        monkeypatch.setattr(vdb, "TRANSCRIBE_PROGRESS_EVERY", 2)
        files = []
        for i in range(3):
            f = tmp_path / f"{i}.ogg"
            f.write_bytes(b"x")
            files.append((i, str(f)))
        cog.bot.database.get_untranscribed_segments.return_value = files + [(9, None), (10, str(tmp_path / "gone"))]
        cog.transcriber.transcribe.side_effect = [RuntimeError("decode"), "x" * 150, "  "]
        ctx = make_ctx()

        run(cog.transcribe_past.callback(cog, ctx))

        stored = [c.args for c in cog.bot.database.set_segment_transcript.await_args_list]
        assert stored == [(0, "Blank"), (1, "x" * 150), (2, "Blank")]
        progress = ctx.send.return_value
        assert progress.edit.await_count == 2
        assert "Processed **3**" in sent_embed(progress.edit).description

    def test_nothing_to_transcribe(self, cog):
        cog.bot.database.get_untranscribed_segments.return_value = []
        ctx = make_ctx()
        run(cog.transcribe_past.callback(cog, ctx))
        assert "No untranscribed segments" in sent_embed(ctx.send).description

    def test_transcriber_not_running(self, cog):
        cog.transcriber = None
        ctx = make_ctx()
        run(cog.transcribe_past.callback(cog, ctx))
        assert "not running" in sent_embed(ctx.send).description


# ── Settings, status, perf ──────────────────────────────────────────────

class TestSettingsCommands:
    def test_setchannel(self, cog):
        ctx = make_ctx()
        run(cog.set_channel.callback(cog, ctx, make_channel("lounge", channel_id=5)))
        cog.bot.database.set_primary_channel.assert_awaited_once_with(GUILD, 5)
        assert "**lounge**" in sent_embed(ctx.send).description

    def test_retention(self, cog):
        ctx = make_ctx()
        run(cog.set_retention.callback(cog, ctx, 30))
        cog.bot.database.set_retention_days.assert_awaited_once_with(GUILD, 30)

    @pytest.mark.parametrize("days", [0, 366])
    def test_retention_out_of_range(self, cog, days):
        ctx = make_ctx()
        run(cog.set_retention.callback(cog, ctx, days))
        assert "between 1 and 365" in sent_embed(ctx.send).description
        cog.bot.database.set_retention_days.assert_not_awaited()

    def test_status_while_recording(self, cog):
        recorder = fake_recorder(channel=make_channel("voice"))
        recorder.user_streams = {1: object(), 2: object()}
        cog.recorders[GUILD] = recorder
        guild = make_guild(members={1: member(1)})
        guild.get_channel.return_value = make_channel("primary")
        cog.bot.database.get_settings.return_value = _settings(primary_channel_id=7, retention_days=14)
        cog.bot.database.get_participants.return_value = [(1, "a", "t")]
        cog.bot.database.get_talk_time_by_user.side_effect = [
            [(1, 30.0), (2, 0.0)],
            [(1, 7300.0), (2, 125.0)],
        ]
        ctx = make_ctx(guild=guild)

        run(cog.recording_status.callback(cog, ctx))

        fields = {f.name: f.value for f in sent_embed(ctx.send).fields}
        assert fields["Status"] == "🔴 Recording"
        assert fields["Channel"] == "voice" and fields["Active Streams"] == "2"
        assert fields["Primary Channel"] == "primary" and fields["Retention"] == "14 days"
        week = fields["🗣️ Share of Voice — Past Week"]
        assert "**user1** 30s (100%)" in week and "**User 2** 0s (0%)" in week
        alltime = fields["🗣️ Share of Voice — All Time"]
        assert "2h 1m" in alltime and "2m 5s" in alltime

    def test_status_when_idle_with_no_data(self, cog):
        cog.bot.database.get_settings.return_value = _settings()
        cog.bot.database.get_participants.return_value = []
        cog.bot.database.get_talk_time_by_user.side_effect = [[], [(1, 0.0)]]
        ctx = make_ctx()

        run(cog.recording_status.callback(cog, ctx))

        fields = {f.name: f.value for f in sent_embed(ctx.send).fields}
        assert fields["Status"] == "⚪ Idle" and fields["Primary Channel"] == "Not set"
        assert fields["🗣️ Share of Voice — Past Week"] == "*No data*"
        assert fields["🗣️ Share of Voice — All Time"] == "*No data*"

    def test_perfstats(self, cog):
        cog.bot.database.get_perf_stats.return_value = [("remux", 3, 1.5, None), ("transcribe", 2, 4.0, 3.25)]
        ctx = make_ctx()
        run(cog.perf_stats.callback(cog, ctx, 0))
        embed = sent_embed(ctx.send)
        assert "last 1 days" in embed.description
        assert [f.name for f in embed.fields] == ["Remux", "Transcribe"]
        assert "24h: `—`" in embed.fields[0].value and "24h: `3.25s`" in embed.fields[1].value
        assert embed.footer.text == "Pipeline total: 5.50s per 60s segment"

    def test_perfstats_without_data(self, cog):
        cog.bot.database.get_perf_stats.return_value = []
        ctx = make_ctx()
        run(cog.perf_stats.callback(cog, ctx, 7))
        ctx.send.assert_awaited_once_with("No performance data recorded yet.", ephemeral=True)


# ── Auto-rejoin and voice health ────────────────────────────────────────

class TestAutoRejoinLoop:
    def test_each_guild_is_checked_in_isolation(self, cog, caplog):
        g1, g2, g3 = make_guild(), make_guild(), make_guild()
        g1.id, g2.id, g3.id = 1, 2, 3
        cog.recorders[1] = fake_recorder()
        cog.bot.guilds = [g1, g2, g3]
        cog._check_voice_health = AsyncMock()
        cog._try_auto_join = AsyncMock(side_effect=[RuntimeError("boom"), None])

        run(cog.auto_rejoin_loop.coro(cog))

        cog._check_voice_health.assert_awaited_once_with(g1, cog.recorders[1])
        assert cog._try_auto_join.await_count == 2
        assert "Voice health/auto-join check failed" in caplog.text

    def test_waits_for_the_bot_to_be_ready(self, cog):
        cog.bot.wait_until_ready = AsyncMock()
        run(cog.before_auto_rejoin())
        cog.bot.wait_until_ready.assert_awaited_once()


class TestVoiceHealth:
    def _stale_recorder(self, humans=1):
        members = [member(i) for i in range(humans)] + [member(99, bot=True)]
        return fake_recorder(channel=make_channel(members=members), stale=500.0)

    def test_healthy_audio_clears_the_soft_reconnect_flag(self, cog):
        cog._soft_reconnect_tried.add(GUILD)
        run(cog._check_voice_health(make_guild(), fake_recorder(stale=1.0)))
        assert GUILD not in cog._soft_reconnect_tried

    def test_empty_channel_is_left_alone(self, cog):
        vc = FakeVC()
        run(cog._check_voice_health(make_guild(voice_client=vc), self._stale_recorder(humans=0)))
        vc.move_to.assert_not_awaited()

    def test_first_stale_check_soft_reconnects(self, cog):
        vc = FakeVC()
        recorder = self._stale_recorder()
        run(cog._check_voice_health(make_guild(voice_client=vc), recorder))
        vc.move_to.assert_awaited_once_with(recorder.channel)
        recorder.pause_listening.assert_called_once()
        recorder.resume_listening.assert_called_once()
        assert GUILD in cog._soft_reconnect_tried

    def test_soft_reconnect_failure_is_logged(self, cog, caplog):
        vc = FakeVC()
        vc.move_to.side_effect = discord.ClientException("nope")
        run(cog._check_voice_health(make_guild(voice_client=vc), self._stale_recorder()))
        assert "Soft reconnect failed" in caplog.text

    def test_second_stale_check_hard_reconnects(self, cog, recorder_cls):
        old_vc = FakeVC()
        old_vc.disconnect.side_effect = RuntimeError("already gone")
        guild = make_guild(voice_client=old_vc)
        old = self._stale_recorder()
        cog.recorders[GUILD] = old
        cog._soft_reconnect_tried.add(GUILD)
        cog.bot.database.get_settings.return_value = _settings()
        new_vc = FakeVC()
        cog._connect_voice = AsyncMock(return_value=new_vc)

        run(cog._check_voice_health(guild, old))

        old.stop.assert_awaited_once()
        (new,) = recorder_cls
        new.start.assert_awaited_once_with(new_vc)
        assert cog.recorders[GUILD] is new
        assert GUILD not in cog._soft_reconnect_tried

    def test_hard_reconnect_when_the_voice_client_is_gone(self, cog, recorder_cls, caplog):
        cog.bot.database.get_settings.return_value = _settings()
        cog._connect_voice = AsyncMock(return_value=None)
        run(cog._check_voice_health(make_guild(), self._stale_recorder()))
        assert "hard reconnect failed" in caplog.text
        assert recorder_cls == []

    def test_hard_reconnect_error_is_logged(self, cog, recorder_cls, caplog):
        cog.bot.database.get_settings.return_value = _settings()
        cog._connect_voice = AsyncMock(side_effect=RuntimeError("udp"))
        run(cog._check_voice_health(make_guild(), self._stale_recorder()))
        assert "hard reconnect failed for Guild: udp" in caplog.text


class TestAutoJoin:
    def _guild_with(self, *channels):
        g = make_guild()
        g.voice_channels = list(channels)
        return g

    def test_joins_the_busiest_channel_with_a_consented_member(self, cog, recorder_cls):
        quiet = make_channel("quiet", members=[member(1)])
        busy = make_channel("busy", members=[member(1), member(2), member(3)])
        pair = make_channel("pair", members=[member(1), member(4)])
        strangers = make_channel("strangers", members=[member(5), member(6), member(7), member(8)])
        guild = self._guild_with(quiet, pair, busy, strangers)
        cog.bot.database.get_settings.return_value = _settings()
        cog.bot.database.get_consented_user_ids.return_value = {1}
        vc = FakeVC()
        cog._connect_voice = AsyncMock(return_value=vc)

        run(cog._try_auto_join(guild))

        cog._connect_voice.assert_awaited_once_with(busy)
        assert cog.recorders[GUILD] is recorder_cls[0]

    def test_disabled_guild_is_skipped(self, cog):
        cog.bot.database.get_settings.return_value = _settings(enabled=False)
        run(cog._try_auto_join(self._guild_with()))
        cog.bot.database.get_consented_user_ids.assert_not_awaited()

    def test_no_eligible_channel(self, cog):
        cog.bot.database.get_settings.return_value = _settings()
        cog.bot.database.get_consented_user_ids.return_value = set()
        cog._connect_voice = AsyncMock()
        run(cog._try_auto_join(self._guild_with(make_channel(members=[member(1), member(2)]))))
        cog._connect_voice.assert_not_awaited()

    def _eligible(self, cog):
        cog.bot.database.get_settings.return_value = _settings()
        cog.bot.database.get_consented_user_ids.return_value = {1}
        return self._guild_with(make_channel(members=[member(1), member(2)]))

    def test_recording_started_meanwhile(self, cog):
        guild = self._eligible(cog)
        cog.recorders[GUILD] = fake_recorder()
        cog._connect_voice = AsyncMock()
        run(cog._try_auto_join(guild))
        cog._connect_voice.assert_not_awaited()

    def test_connect_failure(self, cog, recorder_cls):
        guild = self._eligible(cog)
        cog._connect_voice = AsyncMock(return_value=None)
        run(cog._try_auto_join(guild))
        assert cog.recorders == {}

    def test_start_error_is_logged(self, cog, monkeypatch, caplog):
        guild = self._eligible(cog)
        cog._connect_voice = AsyncMock(return_value=FakeVC())
        broken = fake_recorder()
        broken.start.side_effect = RuntimeError("sink")
        monkeypatch.setattr(vdb, "VoiceRecorder", MagicMock(return_value=broken))
        run(cog._try_auto_join(guild))
        assert "Auto-join failed for Guild: sink" in caplog.text
        assert cog.recorders == {}


class TestVoiceStateListener:
    def _member(self, guild):
        m = member(1)
        m.guild = guild
        return m

    def test_bots_are_ignored(self, cog):
        m = member(1, bot=True)
        run(cog.on_voice_state_update(m, None, None))

    def test_no_recorder(self, cog):
        run(cog.on_voice_state_update(self._member(make_guild()), None, None))

    def test_change_in_another_channel(self, cog):
        recorder = fake_recorder()
        cog.recorders[GUILD] = recorder
        before = SimpleNamespace(channel=make_channel("elsewhere"))
        run(cog.on_voice_state_update(self._member(make_guild()), before, None))
        recorder.stop.assert_not_awaited()

    def test_consented_member_still_present(self, cog):
        channel = make_channel(members=[member(1)])
        recorder = fake_recorder(channel=channel)
        recorder.consented_users = {1}
        cog.recorders[GUILD] = recorder
        run(cog.on_voice_state_update(self._member(make_guild()), SimpleNamespace(channel=channel), None))
        recorder.stop.assert_not_awaited()

    def test_last_consented_member_leaving_stops_recording(self, cog):
        channel = make_channel(members=[member(2), member(9, bot=True)])
        recorder = fake_recorder(channel=channel)
        recorder.consented_users = {1}
        cog.recorders[GUILD] = recorder
        vc = FakeVC()
        guild = make_guild(voice_client=vc)

        run(cog.on_voice_state_update(self._member(guild), SimpleNamespace(channel=channel), None))

        recorder.stop.assert_awaited_once()
        vc.disconnect.assert_awaited_once_with(force=True)
        assert cog.recorders == {}

    def test_stop_race_with_no_voice_client(self, cog):
        channel = make_channel()
        recorder = fake_recorder(channel=channel)
        cog.recorders[GUILD] = recorder
        run(cog.on_voice_state_update(self._member(make_guild()), SimpleNamespace(channel=channel), None))
        recorder.stop.assert_awaited_once()


class TestRaces:
    def test_auto_join_keeps_the_first_of_equally_busy_channels(self, cog, recorder_cls):
        first = make_channel("first", members=[member(1), member(2)])
        second = make_channel("second", members=[member(1), member(3)])
        guild = make_guild()
        guild.voice_channels = [first, second]
        cog.bot.database.get_settings.return_value = _settings()
        cog.bot.database.get_consented_user_ids.return_value = {1}
        cog._connect_voice = AsyncMock(return_value=FakeVC())

        run(cog._try_auto_join(guild))

        cog._connect_voice.assert_awaited_once_with(first)

    def test_recorder_already_removed_when_the_listener_takes_the_lock(self, cog):
        channel = make_channel()
        cog.recorders[GUILD] = fake_recorder(channel=channel)
        m = member(1)
        m.guild = make_guild()

        async def _go():
            lock = cog._guild_lock(GUILD)
            await lock.acquire()
            task = asyncio.create_task(
                cog.on_voice_state_update(m, SimpleNamespace(channel=channel), None)
            )
            await asyncio.sleep(0)
            cog.recorders.clear()  # e.g. /stoprecord won the race
            lock.release()
            await task

        run(_go())
