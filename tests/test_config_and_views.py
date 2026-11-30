"""Path resolution, the live-data guard, and clip duration defaulting."""

import os

import pytest

import config
from cogs.voicedatabase import _ClipSelectView

default_duration = _ClipSelectView._default_duration


def _seg(start_ts, end_ts):
    """Minimal segment tuple — only indices 4 (start) and 5 (end) are read."""
    return (1, 2, 3, 4, start_ts, end_ts, "/tmp/x.ogg", 0, None)


class TestPathResolution:
    def test_env_override_is_made_absolute(self, monkeypatch, tmp_path):
        monkeypatch.setenv("DVD_TEST_PATH", str(tmp_path / "custom"))
        assert config._path("DVD_TEST_PATH", "fallback") == str(tmp_path / "custom")

    def test_relative_env_value_is_resolved_not_left_relative(self, monkeypatch):
        monkeypatch.setenv("DVD_TEST_PATH", "some/relative/dir")
        result = config._path("DVD_TEST_PATH", "fallback")
        assert os.path.isabs(result)

    def test_unset_falls_back_to_a_project_relative_default(self, monkeypatch):
        monkeypatch.delenv("DVD_TEST_PATH", raising=False)
        result = config._path("DVD_TEST_PATH", "recordings")
        assert os.path.isabs(result)
        assert result.endswith("recordings")

    def test_blank_env_value_is_treated_as_unset(self, monkeypatch):
        monkeypatch.setenv("DVD_TEST_PATH", "   ")
        assert config._path("DVD_TEST_PATH", "recordings").endswith("recordings")

    def test_all_configured_paths_are_absolute(self):
        for path in (config.DB_PATH, config.RECORDINGS_PATH, config.CLIPS_PATH,
                     config.LOGS_PATH, config.SCHEMA_PATH):
            assert os.path.isabs(path), path


class TestLiveDataGuard:
    """The autouse guard in conftest is only useful if it still fires."""

    def test_blocks_opening_the_real_database(self):
        with pytest.raises(AssertionError, match="live bot data"):
            open(config.DB_PATH, "rb")

    def test_blocks_writing_into_recordings(self):
        with pytest.raises(AssertionError, match="live bot data"):
            os.makedirs(os.path.join(config.RECORDINGS_PATH, "guard-check"))

    def test_blocks_deleting_a_clip(self):
        with pytest.raises(AssertionError, match="live bot data"):
            os.remove(os.path.join(config.CLIPS_PATH, "clip_x.ogg"))

    def test_allows_tmp_path(self, tmp_path):
        (tmp_path / "fine.txt").write_text("ok")
        assert (tmp_path / "fine.txt").read_text() == "ok"


class TestIntConfig:
    def test_parses_a_valid_value(self, monkeypatch):
        monkeypatch.setenv("DVD_TEST_INT", "42")
        assert config._int("DVD_TEST_INT", 7) == 42

    @pytest.mark.parametrize("raw", ["", "   ", "not-a-number", "1.5"])
    def test_falls_back_rather_than_crashing_at_import(self, monkeypatch, raw):
        monkeypatch.setenv("DVD_TEST_INT", raw)
        assert config._int("DVD_TEST_INT", 7) == 7


class TestDefaultDuration:
    def test_ongoing_segment_falls_back_to_one_minute(self):
        assert default_duration(_seg(1000.0, None)) == "1"

    def test_exact_minute(self):
        assert default_duration(_seg(1000.0, 1060.0)) == "1"

    def test_rounds_up_to_whole_minutes(self):
        assert default_duration(_seg(1000.0, 1061.0)) == "2"
        assert default_duration(_seg(1000.0, 1180.0)) == "3"
        assert default_duration(_seg(1000.0, 1181.0)) == "4"

    def test_sub_minute_segment_still_offers_one_minute(self):
        assert default_duration(_seg(1000.0, 1005.0)) == "1"

    def test_zero_length_segment_does_not_produce_zero(self):
        # "0" would be rejected by the modal's own 1..60 validation.
        assert default_duration(_seg(1000.0, 1000.0)) == "1"


def test_ensure_directories_creates_every_writable_dir(monkeypatch, tmp_path):
    monkeypatch.setattr(config, "DB_PATH", str(tmp_path / "data" / "db.sqlite"))
    monkeypatch.setattr(config, "RECORDINGS_PATH", str(tmp_path / "rec"))
    monkeypatch.setattr(config, "CLIPS_PATH", str(tmp_path / "clips"))
    monkeypatch.setattr(config, "LOGS_PATH", str(tmp_path / "logs"))

    config.ensure_directories()
    config.ensure_directories()  # idempotent

    assert sorted(p.name for p in tmp_path.iterdir()) == ["clips", "data", "logs", "rec"]


def test_int_setting_falls_back_on_a_typo(monkeypatch):
    monkeypatch.setenv("DVD_TEST_INT", "seven")
    assert config._int("DVD_TEST_INT", 7) == 7
    monkeypatch.setenv("DVD_TEST_INT", "12")
    assert config._int("DVD_TEST_INT", 7) == 12
