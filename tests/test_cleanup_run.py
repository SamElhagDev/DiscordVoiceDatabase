"""The retention sweep: which files and rows it removes, and how it fails."""

import asyncio
from unittest.mock import AsyncMock

import pytest

from recording import cleanup
from recording.cleanup import SegmentCleanup


def run(coro):
    return asyncio.run(coro)


@pytest.fixture
def recordings_root(tmp_path, monkeypatch):
    root = tmp_path / "recordings"
    root.mkdir()
    monkeypatch.setattr(cleanup, "RECORDINGS_PATH", str(root))
    return root


def _fake_db(expired):
    db = AsyncMock()
    db.get_expired_segments_per_guild.return_value = expired
    return db


def test_expired_segments_lose_their_files_rows_and_empty_dirs(recordings_root):
    user_dir = recordings_root / "111" / "222"
    user_dir.mkdir(parents=True)
    ogg = user_dir / "1000.ogg"
    pcm = user_dir / "1000.pcm"
    ogg.write_bytes(b"ogg")
    pcm.write_bytes(b"pcm")
    db = _fake_db([(7, str(ogg))])

    run(SegmentCleanup(db, default_retention_days=3)._run_cleanup())

    db.get_expired_segments_per_guild.assert_awaited_once_with(3)
    assert not ogg.exists() and not pcm.exists()
    assert not (recordings_root / "111").exists()
    db.delete_perf_logs_by_segment_ids.assert_awaited_once_with([7])
    db.delete_favorites_by_segment_ids.assert_awaited_once_with([7])
    db.delete_segments_by_ids.assert_awaited_once_with([7])


def test_files_already_gone_still_drop_the_rows(recordings_root):
    db = _fake_db([(1, str(recordings_root / "missing.ogg"))])

    run(SegmentCleanup(db)._run_cleanup())

    db.delete_segments_by_ids.assert_awaited_once_with([1])


def test_nothing_expired_touches_nothing(recordings_root):
    db = _fake_db([])

    run(SegmentCleanup(db)._run_cleanup())

    db.delete_segments_by_ids.assert_not_awaited()


def test_a_file_that_cannot_be_deleted_keeps_its_row(recordings_root, monkeypatch, caplog):
    stuck = str(recordings_root / "stuck.ogg")
    removable = str(recordings_root / "ok.ogg")

    def fake_remove(path):
        if path == stuck:
            raise PermissionError("locked")

    monkeypatch.setattr(cleanup, "_remove_if_present", fake_remove)
    db = _fake_db([(1, stuck), (2, removable)])

    run(SegmentCleanup(db)._run_cleanup())

    db.delete_segments_by_ids.assert_awaited_once_with([2])
    assert "Failed to delete" in caplog.text


def test_every_file_failing_deletes_no_rows(recordings_root, monkeypatch):
    def fake_remove(path):
        raise PermissionError("locked")

    monkeypatch.setattr(cleanup, "_remove_if_present", fake_remove)
    db = _fake_db([(1, str(recordings_root / "a.ogg"))])

    run(SegmentCleanup(db)._run_cleanup())

    db.delete_segments_by_ids.assert_not_awaited()


def test_a_database_error_is_logged_not_raised(recordings_root, caplog):
    db = AsyncMock()
    db.get_expired_segments_per_guild.side_effect = RuntimeError("db locked")

    run(SegmentCleanup(db)._run_cleanup())

    assert "Cleanup error: db locked" in caplog.text


def test_remove_if_present_tolerates_a_missing_file(tmp_path):
    cleanup._remove_if_present(str(tmp_path / "never-existed"))


def test_start_runs_a_cycle_and_stop_cancels_the_loop(recordings_root):
    db = _fake_db([])

    async def _go():
        sweeper = SegmentCleanup(db)
        sweeper.start()
        await asyncio.sleep(0.01)
        sweeper.stop()
        await sweeper._task  # the loop swallows its own cancellation
        return sweeper._task

    task = run(_go())

    assert task.done()
    db.get_expired_segments_per_guild.assert_awaited()


def test_stop_before_start_is_a_no_op():
    SegmentCleanup(AsyncMock()).stop()
