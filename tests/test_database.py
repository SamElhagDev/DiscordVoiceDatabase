"""DatabaseManager against a real SQLite file. asyncio.run keeps it pytest-asyncio free."""

import asyncio
import sqlite3

import aiosqlite
import pytest

from config import SCHEMA_PATH
from database import DatabaseManager

GUILD = 111
OTHER_GUILD = 999
USER = 222
OTHER_USER = 333


def run(coro):
    return asyncio.run(coro)


@pytest.fixture
def db(tmp_path):
    """A DatabaseManager on a fresh database built from the real schema."""
    path = tmp_path / "test.db"

    async def _build():
        connection = await aiosqlite.connect(str(path))
        with open(SCHEMA_PATH, encoding="utf-8") as f:
            await connection.executescript(f.read())
        await connection.commit()
        return DatabaseManager(connection=connection)

    manager = run(_build())
    yield manager
    run(manager.close())


async def _add_segment(db, *, guild_id=GUILD, user_id=USER, start=1000.0, end=1060.0,
                       transcript=None):
    seg_id = await db.add_completed_segment(
        guild_id=guild_id, channel_id=1, user_id=user_id,
        start_ts=start, end_ts=end, file_path=f"/rec/{start}.ogg", file_size=10,
    )
    if transcript is not None:
        await db.set_segment_transcript(seg_id, transcript)
    return seg_id


class TestSchema:
    def test_segments_table_has_transcript_without_the_migration(self, db):
        # Declared in schema.sql, so a fresh DB is complete before the migration.
        async def _check():
            rows = await db.connection.execute("PRAGMA table_info(segments)")
            async with rows as cursor:
                return {r[1] for r in await cursor.fetchall()}

        assert "transcript" in run(_check())

    def test_migration_is_still_safe_to_re_run(self, db):
        # bot.py catches this to stay idempotent.
        async def _migrate():
            with pytest.raises(sqlite3.OperationalError, match="duplicate column name"):
                await db.connection.execute("ALTER TABLE segments ADD COLUMN transcript TEXT")

        run(_migrate())


class TestSegmentQueries:
    def test_guild_filter_narrows_results(self, db):
        async def _check():
            await _add_segment(db, guild_id=GUILD)
            await _add_segment(db, guild_id=OTHER_GUILD, start=2000.0, end=2060.0)

            scoped = await db.get_segments_in_range(USER, 0, 9999, guild_id=GUILD)
            unscoped = await db.get_segments_in_range(USER, 0, 9999)
            return scoped, unscoped

        scoped, unscoped = run(_check())
        assert len(scoped) == 1
        assert len(unscoped) == 2

    def test_row_shape_is_the_documented_nine_columns(self, db):
        async def _check():
            await _add_segment(db, transcript="hello")
            return await db.get_segments_in_range(USER, 0, 9999, guild_id=GUILD)

        (row,) = run(_check())
        assert len(row) == 9
        assert row[4] == 1000.0      # start_ts
        assert row[5] == 1060.0      # end_ts
        assert row[8] == "hello"     # transcript

    def test_ongoing_segment_is_included(self, db):
        async def _check():
            await _add_segment(db, end=None)
            return await db.get_segments_in_range(USER, 0, 9999, guild_id=GUILD)

        assert len(run(_check())) == 1

    def test_search_is_case_insensitive_and_skips_blank(self, db):
        async def _check():
            await _add_segment(db, start=1000.0, transcript="Hello World")
            await _add_segment(db, start=2000.0, end=2060.0, transcript="Blank")
            await _add_segment(db, start=3000.0, end=3060.0, transcript="goodbye")

            hits = await db.search_segments_by_transcript(USER, 0, 9999, "hello", guild_id=GUILD)
            blanks = await db.search_segments_by_transcript(USER, 0, 9999, "Blank", guild_id=GUILD)
            return hits, blanks

        hits, blanks = run(_check())
        assert len(hits) == 1
        assert hits[0][8] == "Hello World"
        assert blanks == [], "'Blank' placeholder rows must never surface in search"

    def test_untranscribed_lookup_respects_the_guild_filter(self, db):
        async def _check():
            await _add_segment(db, guild_id=GUILD)
            await _add_segment(db, guild_id=OTHER_GUILD, start=2000.0, end=2060.0)
            await _add_segment(db, guild_id=GUILD, start=3000.0, end=3060.0, transcript="done")

            return (
                await db.get_untranscribed_segments(guild_id=GUILD),
                await db.get_untranscribed_segments(),
            )

        scoped, unscoped = run(_check())
        assert len(scoped) == 1
        assert len(unscoped) == 2


class TestFavorites:
    def test_add_then_duplicate_reports_false(self, db):
        async def _check():
            seg = await _add_segment(db)
            first = await db.add_favorite(USER, GUILD, seg, USER, 0, 5, "label")
            second = await db.add_favorite(USER, GUILD, seg, USER, 0, 5, "label")
            return first, second, await db.get_favorites(USER, GUILD)

        first, second, favorites = run(_check())
        assert first is True
        assert second is False
        assert len(favorites) == 1, "the duplicate must not have been written"

    def test_same_segment_at_a_different_offset_is_a_distinct_favorite(self, db):
        async def _check():
            seg = await _add_segment(db)
            await db.add_favorite(USER, GUILD, seg, USER, 0, 5, "a")
            await db.add_favorite(USER, GUILD, seg, USER, 120, 5, "b")
            await db.add_favorite(USER, GUILD, seg, USER, 0, 10, "c")
            return await db.get_favorites(USER, GUILD)

        assert len(run(_check())) == 3

    def test_two_users_can_favorite_the_same_clip(self, db):
        async def _check():
            seg = await _add_segment(db)
            mine = await db.add_favorite(USER, GUILD, seg, USER, 0, 5, "x")
            theirs = await db.add_favorite(OTHER_USER, GUILD, seg, USER, 0, 5, "x")
            return mine, theirs, await db.get_favorites(USER, GUILD)

        mine, theirs, my_favorites = run(_check())
        assert mine is True and theirs is True
        assert len(my_favorites) == 1, "users must not see each other's favorites"

    def test_newest_first(self, db):
        async def _check():
            seg = await _add_segment(db)
            await db.add_favorite(USER, GUILD, seg, USER, 0, 5, "older")
            await db.add_favorite(USER, GUILD, seg, USER, 60, 5, "newer")
            return await db.get_favorites(USER, GUILD)

        labels = [row[5] for row in run(_check())]
        assert labels == ["newer", "older"]

    def test_get_and_remove_are_ownership_checked(self, db):
        async def _check():
            seg = await _add_segment(db)
            await db.add_favorite(USER, GUILD, seg, USER, 0, 5, "mine")
            (fav_id, *_), = await db.get_favorites(USER, GUILD)

            stolen = await db.get_favorite(OTHER_USER, fav_id)
            bad_delete = await db.remove_favorite(OTHER_USER, fav_id)
            owned = await db.get_favorite(USER, fav_id)
            good_delete = await db.remove_favorite(USER, fav_id)
            return stolen, bad_delete, owned, good_delete

        stolen, bad_delete, owned, good_delete = run(_check())
        assert stolen is None
        assert bad_delete is False
        assert owned is not None
        assert good_delete is True

    def test_removing_a_missing_favorite_reports_false(self, db):
        assert run(db.remove_favorite(USER, 12345)) is False

    def test_cleanup_drops_favorites_for_purged_segments(self, db):
        async def _check():
            kept = await _add_segment(db, start=1000.0)
            purged = await _add_segment(db, start=2000.0, end=2060.0)
            await db.add_favorite(USER, GUILD, kept, USER, 0, 5, "kept")
            await db.add_favorite(USER, GUILD, purged, USER, 0, 5, "purged")

            await db.delete_favorites_by_segment_ids([purged])
            return await db.get_favorites(USER, GUILD)

        remaining = run(_check())
        assert [row[5] for row in remaining] == ["kept"]

    def test_empty_id_list_is_a_no_op(self, db):
        async def _check():
            seg = await _add_segment(db)
            await db.add_favorite(USER, GUILD, seg, USER, 0, 5, "keep me")
            await db.delete_favorites_by_segment_ids([])
            await db.delete_segments_by_ids([])
            return await db.get_favorites(USER, GUILD)

        assert len(run(_check())) == 1


class TestRetention:
    def test_expired_lookup_honours_per_guild_retention(self, db):
        async def _check():
            import time
            now = time.time()
            old = now - (10 * 86400)
            await _add_segment(db, start=old, end=old + 60)

            # Default 7 days: expired. Guild override of 30 days: not expired.
            default_expired = await db.get_expired_segments_per_guild(7)
            await db.set_retention_days(GUILD, 30)
            after_override = await db.get_expired_segments_per_guild(7)
            return default_expired, after_override

        default_expired, after_override = run(_check())
        assert len(default_expired) == 1
        assert after_override == []


class TestConsent:
    def test_opt_in_opt_out_and_back_in(self, db):
        async def _check():
            steps = [
                await db.register_user(GUILD, USER, "alice"),
                await db.register_user(GUILD, USER, "alice"),
                await db.is_user_registered(GUILD, USER),
                await db.unregister_user(GUILD, USER),
                await db.unregister_user(GUILD, USER),
                await db.is_user_registered(GUILD, USER),
                await db.register_user(GUILD, USER, "alice2"),
            ]
            return steps, await db.get_participants(GUILD)

        steps, participants = run(_check())
        assert steps == [True, False, True, True, False, False, True]
        assert [(p[0], p[1]) for p in participants] == [(USER, "alice2")]

    def test_never_registered_user_cannot_opt_out(self, db):
        assert run(db.unregister_user(GUILD, USER)) is False

    def test_consented_ids_are_per_guild_and_exclude_opt_outs(self, db):
        async def _check():
            await db.register_user(GUILD, USER, "a")
            await db.register_user(GUILD, OTHER_USER, "b")
            await db.register_user(OTHER_GUILD, 444, "c")
            await db.unregister_user(GUILD, OTHER_USER)
            return await db.get_consented_user_ids(GUILD)

        assert run(_check()) == {USER}


class TestSettings:
    def test_defaults_for_an_unconfigured_guild(self, db):
        assert run(db.get_settings(GUILD)) == {
            "primary_channel_id": None,
            "segment_duration_sec": 60,
            "retention_days": 7,
            "enabled": True,
        }

    def test_channel_and_retention_are_upserted_independently(self, db):
        async def _check():
            await db.set_primary_channel(GUILD, 55)
            await db.set_retention_days(GUILD, 30)
            await db.set_primary_channel(GUILD, 66)
            return await db.get_settings(GUILD)

        settings = run(_check())
        assert settings["primary_channel_id"] == 66
        assert settings["retention_days"] == 30

    def test_retention_first_then_channel(self, db):
        async def _check():
            await db.set_retention_days(GUILD, 3)
            await db.set_primary_channel(GUILD, 1)
            return await db.get_settings(GUILD)

        assert run(_check())["retention_days"] == 3


class TestSegmentMaintenance:
    def test_file_size_update_and_lookup_by_id(self, db):
        async def _check():
            seg_id = await _add_segment(db)
            await db.update_segment_file_size(seg_id, 999)
            return await db.get_segment_by_id(seg_id), await db.get_segment_by_id(seg_id + 100)

        row, missing = run(_check())
        assert row[7] == 999
        assert missing is None

    def test_delete_by_ids(self, db):
        async def _check():
            keep = await _add_segment(db, start=1.0)
            drop = await _add_segment(db, start=2.0)
            await db.delete_segments_by_ids([drop])
            await db.delete_segments_by_ids([])
            return keep, await db.get_segments_in_range(USER, 0, 10_000)

        keep, rows = run(_check())
        assert [r[0] for r in rows] == [keep]

    def test_search_without_guild_filter_spans_guilds(self, db):
        async def _check():
            await _add_segment(db, guild_id=GUILD, transcript="hello there")
            await _add_segment(db, guild_id=OTHER_GUILD, start=2000.0, end=2060.0, transcript="HELLO again")
            return await db.search_segments_by_transcript(USER, 0, 10_000, "hello")

        assert len(run(_check())) == 2


class TestTalkTime:
    def test_totals_per_user_since_a_timestamp(self, db):
        async def _check():
            await _add_segment(db, user_id=USER, start=1000.0, end=1060.0)
            await _add_segment(db, user_id=USER, start=2000.0, end=2030.0)
            await _add_segment(db, user_id=OTHER_USER, start=3000.0, end=3010.0)
            await _add_segment(db, user_id=OTHER_USER, guild_id=OTHER_GUILD, start=3000.0, end=3500.0)
            return (
                await db.get_talk_time_by_user(GUILD),
                await db.get_talk_time_by_user(GUILD, since_ts=1500.0),
            )

        all_time, recent = run(_check())
        assert all_time == [(USER, 90.0), (OTHER_USER, 10.0)]
        assert recent == [(USER, 30.0), (OTHER_USER, 10.0)]


class TestPerfLogs:
    def test_stats_normalise_to_a_60s_segment_and_split_out_24h(self, db, monkeypatch):
        import database as database_mod

        async def _check():
            monkeypatch.setattr(database_mod.time, "time", lambda: 1000.0)
            await db.log_perf(1, "remux", 1.0, 60.0)   # old: 1.0s per 60s
            monkeypatch.setattr(database_mod.time, "time", lambda: 5000.0)
            await db.log_perf(2, "remux", 1.5, 30.0)   # recent: 3.0s per 60s
            await db.log_perf(3, "rotate", 0.1, 0.0)   # no audio — excluded
            return await db.get_perf_stats(since_ts=0.0, since_24h_ts=4000.0)

        rows = run(_check())
        assert len(rows) == 1
        method, count, avg_60s, avg_24h = rows[0]
        assert (method, count) == ("remux", 2)
        assert avg_60s == pytest.approx(2.0)
        assert avg_24h == pytest.approx(3.0)

    def test_delete_by_segment_ids(self, db):
        async def _check():
            await db.log_perf(1, "remux", 1.0, 60.0)
            await db.log_perf(2, "remux", 1.0, 60.0)
            await db.delete_perf_logs_by_segment_ids([1])
            await db.delete_perf_logs_by_segment_ids([])
            return await db.get_perf_stats(0.0, 0.0)

        assert run(_check())[0][1] == 1


def test_purging_segments_without_favorites_is_quiet(db, caplog):
    run(db.delete_favorites_by_segment_ids([12345]))
    assert "favorite(s) for purged segments" not in caplog.text
