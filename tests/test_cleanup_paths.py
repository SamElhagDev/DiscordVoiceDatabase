"""Empty-directory pruning. The stop condition is what keeps it in the tree."""

import os

import pytest

from recording import cleanup
from recording.cleanup import SegmentCleanup


@pytest.fixture
def recordings_root(tmp_path, monkeypatch):
    root = tmp_path / "recordings"
    root.mkdir()
    monkeypatch.setattr(cleanup, "RECORDINGS_PATH", str(root))
    return root


def test_prunes_empty_guild_and_user_directories(recordings_root):
    leaf = recordings_root / "111" / "222"
    leaf.mkdir(parents=True)

    SegmentCleanup._prune_empty_dirs(str(leaf))

    assert not leaf.exists()
    assert not (recordings_root / "111").exists()
    assert recordings_root.exists(), "the root itself must survive"


def test_stops_at_a_directory_that_still_has_files(recordings_root):
    leaf = recordings_root / "111" / "222"
    leaf.mkdir(parents=True)
    (recordings_root / "111" / "keep.ogg").write_bytes(b"x")

    SegmentCleanup._prune_empty_dirs(str(leaf))

    assert not leaf.exists()
    assert (recordings_root / "111").exists(), "non-empty parent must survive"


def test_never_climbs_above_the_recordings_root(recordings_root, tmp_path):
    # A walk that escaped containment would delete this on its way up.
    outside = tmp_path / "important"
    outside.mkdir()

    leaf = recordings_root / "111"
    leaf.mkdir()
    SegmentCleanup._prune_empty_dirs(str(leaf))

    assert outside.exists()
    assert recordings_root.exists()
    assert tmp_path.exists()


def test_path_outside_the_root_is_left_completely_alone(recordings_root, tmp_path):
    # Never matches the root, so the old equality check would climb past it.
    stray = tmp_path / "elsewhere" / "deep"
    stray.mkdir(parents=True)

    SegmentCleanup._prune_empty_dirs(str(stray))

    assert stray.exists()
    assert stray.parent.exists()


def test_root_itself_is_never_removed(recordings_root):
    SegmentCleanup._prune_empty_dirs(str(recordings_root))
    assert recordings_root.exists()


def test_missing_directory_is_not_an_error(recordings_root):
    SegmentCleanup._prune_empty_dirs(str(recordings_root / "does" / "not" / "exist"))
    assert recordings_root.exists()


def test_remove_if_present_tolerates_a_missing_file(tmp_path):
    target = tmp_path / "gone.ogg"
    cleanup._remove_if_present(str(target))  # must not raise

    target.write_bytes(b"x")
    cleanup._remove_if_present(str(target))
    assert not target.exists()


def test_recordings_root_is_absolute():
    # A relative value would resolve differently per working directory.
    assert os.path.isabs(cleanup.RECORDINGS_PATH)
