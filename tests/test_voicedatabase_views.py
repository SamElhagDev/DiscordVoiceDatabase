"""VoiceDatabase cog UI: the clip modals, the segment menu, and the favorites menu.

discord.ui views need a running loop, so each test builds them inside run().
"""

from unittest.mock import AsyncMock, MagicMock

import discord
import pytest

from cogs.voicedatabase import (
    VoiceDatabase,
    _ClipSelectView,
    _DownloadModal,
    _FavoriteModal,
    _FavoriteSelectView,
    _PlayModal,
    _report_modal_error,
)
from voice_fakes import (
    GUILD, INVOKER, T0, TARGET, fake_recorder, make_channel, make_guild,
    make_interaction, member, run, seg, sent_embed, target_user,
)


@pytest.fixture
def cog():
    bot = MagicMock()
    bot.database = AsyncMock()
    c = VoiceDatabase(bot)
    c.retriever = AsyncMock()
    c._play_audio_in_voice = AsyncMock(return_value=None)
    c._deliver_clip_file = AsyncMock()
    return c


def _buttons(view):
    return {item.label: item for item in view.children if isinstance(item, discord.ui.Button)}


def _select(view):
    return next(item for item in view.children if isinstance(item, discord.ui.Select))


# ── Modal error reporting ───────────────────────────────────────────────

class TestReportModalError:
    def test_uses_the_response_when_unspent(self):
        i = make_interaction(done=False)
        run(_report_modal_error(i, ValueError("x")))
        assert "Something went wrong: `x`" in sent_embed(i.response.send_message).description

    def test_uses_a_followup_after_defer(self):
        i = make_interaction(done=True)
        run(_report_modal_error(i, ValueError("x")))
        i.followup.send.assert_awaited_once()

    def test_delivery_failure_is_swallowed(self):
        i = make_interaction(done=True)
        i.followup.send.side_effect = discord.HTTPException(MagicMock(status=500, reason="x"), "gone")
        run(_report_modal_error(i, ValueError("x")))


# ── Modals ──────────────────────────────────────────────────────────────

def _modal(cls, cog, duration="5", offset="0", segment=None, **extra):
    m = cls(cog=cog, seg=segment or seg(1), target_user=target_user(), default_duration="2", **extra)
    m.duration._value = duration
    m.start_offset._value = offset
    return m


class TestModalInputs:
    @pytest.mark.parametrize("duration, offset, message", [
        ("five", "0", "Duration must be a number."),
        ("5", "x", "Offset must be a number."),
        ("0", "0", "Duration must be between 1 and 60."),
        ("61", "0", "Duration must be between 1 and 60."),
    ])
    def test_bad_input_is_rejected(self, cog, duration, offset, message):
        async def _go():
            m = _modal(_DownloadModal, cog, duration, offset)
            i = make_interaction()
            await m.on_submit(i)
            return i

        i = run(_go())
        assert i.response.send_message.await_args.args[0] == message
        cog.retriever.retrieve_clip.assert_not_awaited()

    def test_blank_offset_means_zero_and_default_duration_is_prefilled(self, cog):
        async def _go():
            m = _modal(_DownloadModal, cog, "3", "")
            return m.duration.default, await m._parse_inputs(make_interaction())

        assert run(_go()) == ("2", (3, 0))

    def test_on_error_reports_to_the_user(self, cog):
        async def _go():
            i = make_interaction()
            await _modal(_PlayModal, cog).on_error(i, RuntimeError("boom"))
            return i

        assert "boom" in sent_embed(run(_go()).response.send_message).description

    @pytest.mark.parametrize("cls", [_PlayModal, _DownloadModal])
    def test_validation_failure_stops_before_any_work(self, cog, cls):
        async def _go():
            await _modal(cls, cog, "abc").on_submit(make_interaction())

        run(_go())
        cog.retriever.retrieve_clip.assert_not_awaited()


class TestPlayModal:
    def _submit(self, cog, interaction, offset="2"):
        async def _go():
            await _modal(_PlayModal, cog, "5", offset).on_submit(interaction)

        run(_go())

    def test_plays_from_the_anchor_with_the_offset(self, cog):
        channel = make_channel()
        i = make_interaction(guild=make_guild(members={INVOKER: member(INVOKER, voice_channel=channel)}))
        cog.retriever.retrieve_clip.return_value = "/clips/c.ogg"

        self._submit(cog, i)

        kwargs = cog.retriever.retrieve_clip.await_args.kwargs
        assert kwargs["anchor_seg"][0] == 1 and kwargs["offset_sec"] == 120 and kwargs["duration_minutes"] == 5
        assert cog._play_audio_in_voice.await_args.args[1] is channel
        assert "Playing for <@333>" in sent_embed(i.followup.send).description

    def test_falls_back_to_the_recording_channel_and_reports_errors(self, cog):
        recorder = fake_recorder()
        cog.recorders[GUILD] = recorder
        cog.retriever.retrieve_clip.return_value = "/clips/c.ogg"
        cog._play_audio_in_voice.return_value = "Playback failed: `x`"
        i = make_interaction()

        self._submit(cog, i)

        assert cog._play_audio_in_voice.await_args.args[1] is recorder.channel
        assert sent_embed(i.followup.send).description == "Playback failed: `x`"

    def test_no_voice_channel(self, cog):
        i = make_interaction()
        self._submit(cog, i)
        assert "Join a voice channel first" in sent_embed(i.followup.send).description

    def test_no_audio(self, cog):
        cog.recorders[GUILD] = fake_recorder()
        cog.retriever.retrieve_clip.return_value = None
        i = make_interaction()
        self._submit(cog, i)
        assert "No audio found" in sent_embed(i.followup.send).description


class TestDownloadModal:
    def test_delivers_the_clip(self, cog):
        cog.retriever.retrieve_clip.return_value = "/clips/c.ogg"
        i = make_interaction()

        async def _go():
            await _modal(_DownloadModal, cog, "4", "1").on_submit(i)

        run(_go())

        _, path, embed = cog._deliver_clip_file.await_args.args
        assert path == "/clips/c.ogg" and "**Duration:** 4 min" in embed.description

    def test_no_audio(self, cog):
        cog.retriever.retrieve_clip.return_value = None
        i = make_interaction()

        async def _go():
            await _modal(_DownloadModal, cog).on_submit(i)

        run(_go())
        assert "No audio found" in sent_embed(i.followup.send).description
        cog._deliver_clip_file.assert_not_awaited()


class TestFavoriteModal:
    def _submit(self, cog, segment, duration="5", offset="0"):
        i = make_interaction()

        async def _go():
            m = _modal(_FavoriteModal, cog, duration, offset, segment=segment, owner_id=INVOKER)
            await m.on_submit(i)

        run(_go())
        return i

    def test_saves_with_a_transcript_snippet(self, cog):
        cog.bot.database.add_favorite.return_value = True
        i = self._submit(cog, seg(4, transcript="t" * 100), offset="3")

        kwargs = cog.bot.database.add_favorite.await_args.kwargs
        assert kwargs["user_id"] == INVOKER and kwargs["segment_id"] == 4
        assert kwargs["offset_sec"] == 180 and kwargs["duration_min"] == 5
        assert kwargs["label"].startswith("Bob · 2026-01-15") and kwargs["label"].endswith(" — " + "t" * 60)
        assert "Saved to your favorites" in sent_embed(i.response.send_message).description

    @pytest.mark.parametrize("transcript", [None, "Blank"])
    def test_label_has_no_snippet_without_speech(self, cog, transcript):
        cog.bot.database.add_favorite.return_value = True
        self._submit(cog, seg(4, transcript=transcript))
        assert " — " not in cog.bot.database.add_favorite.await_args.kwargs["label"]

    def test_duplicate(self, cog):
        cog.bot.database.add_favorite.return_value = False
        i = self._submit(cog, seg(4))
        assert "already in your favorites" in sent_embed(i.response.send_message).description

    def test_invalid_input(self, cog):
        self._submit(cog, seg(4), duration="x")
        cog.bot.database.add_favorite.assert_not_awaited()


# ── Segment menu ────────────────────────────────────────────────────────

def _segments(n, transcript="hello"):
    return [seg(i, start=T0 + i * 100, end=T0 + i * 100 + 75, transcript=transcript) for i in range(n)]


def _clip_view(cog, segments, mode="play"):
    return _ClipSelectView(cog=cog, segments=segments, target_user=target_user(),
                           invoker_id=INVOKER, date="2026-01-15", mode=mode)


class TestClipSelectView:
    @pytest.mark.parametrize("mode, placeholder, footer, has_fav", [
        ("play", "Pick a segment to play...", "to play", True),
        ("download", "Pick a segment to download...", "to download", True),
        ("text", "Pick a segment to view transcript...", "to view its transcript", False),
    ])
    def test_modes(self, cog, mode, placeholder, footer, has_fav):
        async def _go():
            v = _clip_view(cog, _segments(2), mode)
            return v, v.build_embed()

        view, embed = run(_go())
        assert _select(view).placeholder == placeholder
        assert embed.footer.text.endswith(footer)
        assert ("⭐ Favorite" in _buttons(view)) is has_fav
        assert "Page" not in embed.title

    def test_option_and_field_text(self, cog):
        segments = [
            seg(1, transcript="x" * 250),
            seg(2, start=T0 + 100, end=None),
            seg(3, start=T0 + 200, end=T0 + 275),
        ]

        async def _go():
            v = _clip_view(cog, segments)
            return v, v.build_embed()

        view, embed = run(_go())
        options = _select(view).options
        assert options[0].description == "x" * 100
        assert options[1].description == "→ ongoing"
        assert options[2].description.endswith("(1m 15s)")
        assert embed.fields[0].value == "*" + "x" * 200 + "...*"
        assert embed.fields[1].name.endswith("→ ongoing")
        assert embed.fields[2].value == "*No transcript yet*"
        assert not view.multi_day and ", " not in options[0].label

    def test_multi_day_results_show_the_date(self, cog):
        segments = [seg(1), seg(2, start=T0 + 2 * 86400, end=T0 + 2 * 86400 + 60)]

        async def _go():
            return _clip_view(cog, segments)

        view = run(_go())
        assert view.multi_day
        assert _select(view).options[0].label.startswith("Jan 15, ")

    def test_pagination(self, cog):
        interaction = make_interaction()

        async def _go():
            v = _clip_view(cog, _segments(25))
            buttons = _buttons(v)
            assert buttons["⏮ First"].disabled and buttons["◀ Prev"].disabled
            assert buttons["1/3"].disabled and not buttons["Next ▶"].disabled
            pages = []
            for label in ("Next ▶", "Last ⏭", "◀ Prev", "⏮ First"):
                await _buttons(v)[label].callback(interaction)
                pages.append(v.page)
            await v._goto_page(interaction, 2)
            last_page_ids = [o.value for o in _select(v).options]
            return pages, last_page_ids, _buttons(v), v.build_embed()

        pages, last_ids, buttons, embed = run(_go())
        assert pages == [1, 2, 1, 0]
        assert last_ids == [str(i) for i in range(20, 25)]
        assert buttons["Last ⏭"].disabled and buttons["Next ▶"].disabled
        assert "(Page 3/3)" in embed.title
        assert interaction.response.edit_message.await_count == 5

    def test_favorite_toggle_switches_the_menu_and_back(self, cog):
        interaction = make_interaction()

        async def _go():
            v = _clip_view(cog, _segments(1))
            await _buttons(v)["⭐ Favorite"].callback(interaction)
            state = (v.favorite_mode, _select(v).placeholder, v.build_embed().footer.text, "⬅ Back" in _buttons(v))
            await _buttons(v)["⬅ Back"].callback(interaction)
            return state, v.favorite_mode

        (fav_mode, placeholder, footer, has_back), after = run(_go())
        assert fav_mode and has_back
        assert placeholder == "Pick a segment to favorite..."
        assert footer.endswith("save to your favorites")
        assert after is False

    def test_only_the_invoker_may_use_it(self, cog):
        async def _go():
            v = _clip_view(cog, _segments(1))
            stranger = make_interaction(user_id=999)
            return await v.interaction_check(stranger), await v.interaction_check(make_interaction()), stranger

        denied, allowed, stranger = run(_go())
        assert denied is False and allowed is True
        assert "Only the person who ran this command" in stranger.response.send_message.await_args.args[0]

    def test_timeout_disables_everything_and_edits_the_message(self, cog):
        async def _go():
            v = _clip_view(cog, _segments(1))
            v.message = MagicMock()
            v.message.edit = AsyncMock()
            await v.on_timeout()
            return v

        view = run(_go())
        assert all(item.disabled for item in view.children)
        embed = view.message.edit.await_args.kwargs["embed"]
        assert "timed out" in embed.footer.text

    def test_timeout_without_message_or_with_a_deleted_one(self, cog):
        async def _go():
            v = _clip_view(cog, _segments(1))
            await v.on_timeout()
            v.message = MagicMock()
            v.message.edit = AsyncMock(side_effect=discord.NotFound(MagicMock(status=404, reason="x"), "gone"))
            await v.on_timeout()

        run(_go())

    def _select_segment(self, cog, segments, mode, seg_id, favorite=False):
        interaction = make_interaction(values=[seg_id])

        async def _go():
            v = _clip_view(cog, segments, mode)
            v.favorite_mode = favorite
            await v.on_select(interaction)

        run(_go())
        return interaction

    def test_select_unknown_segment(self, cog):
        i = self._select_segment(cog, _segments(1), "play", 99)
        assert i.response.send_message.await_args.args[0] == "Segment not found."

    @pytest.mark.parametrize("mode, cls", [("play", _PlayModal), ("download", _DownloadModal)])
    def test_select_opens_the_right_modal(self, cog, mode, cls):
        i = self._select_segment(cog, _segments(1), mode, 0)
        modal = i.response.send_modal.await_args.args[0]
        assert type(modal) is cls and modal.duration.default == "2"

    def test_select_in_favorite_mode_opens_the_favorite_modal(self, cog):
        i = self._select_segment(cog, _segments(1), "play", 0, favorite=True)
        modal = i.response.send_modal.await_args.args[0]
        assert type(modal) is _FavoriteModal and modal.owner_id == INVOKER

    def test_text_mode_sends_the_transcript(self, cog):
        i = self._select_segment(cog, _segments(1, transcript="hi there"), "text", 0)
        assert i.response.send_message.await_args.args[0].endswith("\nhi there")
        i.followup.send.assert_not_awaited()

    def test_long_transcripts_are_split_into_2000_char_messages(self, cog):
        i = self._select_segment(cog, _segments(1, transcript="y" * 4500), "text", 0)
        first = i.response.send_message.await_args.args[0]
        rest = [c.args[0] for c in i.followup.send.await_args_list]
        assert len(first) == 2000 and len(rest) == 2
        assert (first + "".join(rest)).endswith("y" * 4500)

    @pytest.mark.parametrize("transcript", [None, "Blank"])
    def test_text_mode_without_transcript(self, cog, transcript):
        i = self._select_segment(cog, _segments(1, transcript=transcript), "text", 0)
        assert "No transcript available" in i.response.send_message.await_args.args[0]


# ── Favorites menu ──────────────────────────────────────────────────────

def _favorites(n):
    # (id, segment_id, target_user_id, offset_sec, duration_min, label, created_at)
    return [(i, 100 + i, TARGET, 120 if i % 2 else 0, 3, f"fav {i}" if i else None, T0) for i in range(n)]


def _fav_view(cog, favorites, mode="download"):
    return _FavoriteSelectView(cog=cog, favorites=favorites, invoker_id=INVOKER, mode=mode)


class TestFavoriteSelectView:
    @pytest.mark.parametrize("mode, placeholder, footer", [
        ("download", "Pick a favorite to download...", "to download it"),
        ("play", "Pick a favorite to play...", "to play it in voice"),
    ])
    def test_modes(self, cog, mode, placeholder, footer):
        async def _go():
            v = _fav_view(cog, _favorites(2), mode)
            return v, v.build_embed()

        view, embed = run(_go())
        assert _select(view).placeholder == placeholder
        assert embed.footer.text.endswith(footer)

    def test_option_and_field_text(self, cog):
        async def _go():
            v = _fav_view(cog, _favorites(2))
            return v, v.build_embed()

        view, embed = run(_go())
        options = _select(view).options
        assert options[0].label == "Segment 100" and options[0].description == "3 min"
        assert options[1].label == "fav 1" and options[1].description == "3 min, +2m offset"
        assert embed.fields[0].value == "3 min · saved 2026-01-15"
        assert embed.fields[1].value == "3 min · +2m offset · saved 2026-01-15"

    def test_paged_title(self, cog):
        async def _go():
            return _fav_view(cog, _favorites(11)).build_embed()

        assert "(Page 1/2)" in run(_go()).title

    def test_remove_toggle(self, cog):
        interaction = make_interaction()

        async def _go():
            v = _fav_view(cog, _favorites(1))
            await _buttons(v)["🗑 Remove"].callback(interaction)
            state = (_select(v).placeholder, v.build_embed().footer.text, "⬅ Back" in _buttons(v))
            await _buttons(v)["⬅ Back"].callback(interaction)
            return state, v.remove_mode

        (placeholder, footer, has_back), after = run(_go())
        assert placeholder == "Pick a favorite to remove..." and footer.endswith("remove it") and has_back
        assert after is False

    def _pick(self, cog, favorites, fav_id, mode="download", remove=False, guild=None):
        interaction = make_interaction(values=[fav_id], guild=guild)

        async def _go():
            v = _fav_view(cog, favorites, mode)
            v.remove_mode = remove
            await v.on_select(interaction)
            return v

        return run(_go()), interaction

    def test_unknown_favorite(self, cog):
        _, i = self._pick(cog, _favorites(1), 42)
        assert i.response.send_message.await_args.args[0] == "Favorite not found."

    def test_remove_one_of_several_stays_on_a_valid_page(self, cog):
        async def _go():
            interaction = make_interaction(values=[10])
            v = _fav_view(cog, _favorites(11))
            v.remove_mode = True
            v.page = 1
            await v.on_select(interaction)
            return v

        view = run(_go())
        cog.bot.database.remove_favorite.assert_awaited_once_with(INVOKER, 10)
        assert len(view.favorites) == 10 and view.total_pages == 1 and view.page == 0

    def test_removing_the_last_favorite_disables_the_menu(self, cog):
        view, i = self._pick(cog, _favorites(1), 0, remove=True)
        assert all(item.disabled for item in view.children)
        assert i.response.edit_message.await_args.kwargs["embed"].description == "All favorites removed."

    def test_favorite_whose_segment_was_purged(self, cog):
        cog.bot.database.get_segment_by_id.return_value = None
        _, i = self._pick(cog, _favorites(2), 1)
        assert "no longer available" in i.response.send_message.await_args.args[0]

    def test_download(self, cog):
        anchor = seg(101)
        cog.bot.database.get_segment_by_id.return_value = anchor
        cog.retriever.retrieve_clip.return_value = "/clips/f.ogg"

        _, i = self._pick(cog, _favorites(2), 1)

        kwargs = cog.retriever.retrieve_clip.await_args.kwargs
        assert kwargs["anchor_seg"] is anchor and kwargs["offset_sec"] == 120 and kwargs["user_id"] == TARGET
        _, path, embed = cog._deliver_clip_file.await_args.args
        assert path == "/clips/f.ogg" and embed.description == "fav 1"

    def test_download_without_audio(self, cog):
        cog.bot.database.get_segment_by_id.return_value = seg(100)
        cog.retriever.retrieve_clip.return_value = None
        _, i = self._pick(cog, _favorites(1), 0)
        assert "No audio found for that favorite" in sent_embed(i.followup.send).description

    def test_play_in_the_invokers_channel(self, cog):
        channel = make_channel()
        guild = make_guild(members={INVOKER: member(INVOKER, voice_channel=channel)})
        cog.bot.database.get_segment_by_id.return_value = seg(100)
        cog.retriever.retrieve_clip.return_value = "/clips/f.ogg"

        _, i = self._pick(cog, _favorites(1), 0, mode="play", guild=guild)

        assert cog._play_audio_in_voice.await_args.args[1:] == (channel, "/clips/f.ogg")
        assert "Playing ⭐ **Segment 100**" in sent_embed(i.followup.send).description

    def test_play_falls_back_to_the_recording_channel_and_reports_errors(self, cog):
        recorder = fake_recorder()
        cog.recorders[GUILD] = recorder
        cog.bot.database.get_segment_by_id.return_value = seg(101)
        cog.retriever.retrieve_clip.return_value = "/clips/f.ogg"
        cog._play_audio_in_voice.return_value = "Playback failed: `x`"

        _, i = self._pick(cog, _favorites(2), 1, mode="play")

        assert cog._play_audio_in_voice.await_args.args[1] is recorder.channel
        assert sent_embed(i.followup.send).description == "Playback failed: `x`"

    def test_play_without_a_voice_channel(self, cog):
        cog.bot.database.get_segment_by_id.return_value = seg(100)
        _, i = self._pick(cog, _favorites(1), 0, mode="play")
        assert "Join a voice channel first" in sent_embed(i.response.send_message).description
        cog.retriever.retrieve_clip.assert_not_awaited()

    def test_play_without_audio(self, cog):
        cog.recorders[GUILD] = fake_recorder()
        cog.bot.database.get_segment_by_id.return_value = seg(100)
        cog.retriever.retrieve_clip.return_value = None
        _, i = self._pick(cog, _favorites(1), 0, mode="play")
        assert "No audio found for that favorite" in sent_embed(i.followup.send).description
        cog._play_audio_in_voice.assert_not_awaited()
