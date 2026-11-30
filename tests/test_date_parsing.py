"""Date-range parsing. /search folds a bad date into the query; /clip rejects it."""

from datetime import datetime, timedelta

import pytest

from cogs.voicedatabase import EASTERN, VoiceDatabase

parse_range = VoiceDatabase._parse_date_range
parse_search = VoiceDatabase._parse_search_date_range


def _eastern(date_str: str) -> float:
    return datetime.strptime(date_str, "%Y-%m-%d").replace(tzinfo=EASTERN).timestamp()


class TestParseDateRange:
    def test_single_day_spans_exactly_24_hours(self):
        start, end, label = parse_range("2026-05-05", None)
        assert start == _eastern("2026-05-05")
        assert end - start == timedelta(days=1).total_seconds()
        assert label == "2026-05-05"

    def test_range_end_is_inclusive_of_the_final_day(self):
        start, end, label = parse_range("2026-05-05", "2026-05-07")
        assert start == _eastern("2026-05-05")
        # Through the *end* of the 7th, i.e. the start of the 8th.
        assert end == _eastern("2026-05-08")
        assert label == "2026-05-05 to 2026-05-07"

    def test_missing_date_defaults_to_today(self):
        _, _, label = parse_range(None, None)
        assert label == datetime.now(EASTERN).strftime("%Y-%m-%d")

    def test_same_start_and_end_is_one_day(self):
        start, end, _ = parse_range("2026-05-05", "2026-05-05")
        assert end - start == timedelta(days=1).total_seconds()

    @pytest.mark.parametrize("bad", ["05-05-2026", "not-a-date", "2026/05/05", "2026-13-45"])
    def test_invalid_date_is_rejected(self, bad):
        with pytest.raises(ValueError, match="Invalid date format"):
            parse_range(bad, None)

    def test_invalid_end_date_is_rejected(self):
        with pytest.raises(ValueError, match="Invalid end date format"):
            parse_range("2026-05-05", "nonsense")

    def test_backwards_range_is_rejected(self):
        with pytest.raises(ValueError, match="on or after"):
            parse_range("2026-05-07", "2026-05-05")


class TestParseSearchDateRange:
    def test_valid_date_behaves_like_the_strict_parser(self):
        start, end, label, query = parse_search("2026-05-05", None, "hello")
        assert (start, end, label) == parse_range("2026-05-05", None)
        assert query == "hello"

    def test_unparseable_date_becomes_part_of_the_query(self):
        _, _, label, query = parse_search("hello", None, "world")
        assert query == "hello world"
        assert label == datetime.now(EASTERN).strftime("%Y-%m-%d")

    def test_unparseable_date_and_end_date_both_join_the_query(self):
        _, _, _, query = parse_search("hello", "there", "world")
        assert query == "hello there world"

    def test_valid_date_with_unparseable_end_date_keeps_the_date(self):
        _, _, label, query = parse_search("2026-05-05", "world", "hello")
        assert label == "2026-05-05"
        assert query == "world hello"

    def test_backwards_range_is_still_rejected(self):
        with pytest.raises(ValueError, match="on or after"):
            parse_search("2026-05-07", "2026-05-05", "hello")

    def test_empty_query_stays_empty_so_the_command_can_reject_it(self):
        _, _, _, query = parse_search("2026-05-05", None, "")
        assert query == ""


class TestSearchDateRangeEdges:
    def test_missing_date_defaults_to_today(self):
        start, end, label, query = VoiceDatabase._parse_search_date_range(None, None, "hi")
        assert end - start in (23 * 3600, 24 * 3600, 25 * 3600)
        assert query == "hi"

    def test_valid_range_spans_both_days(self):
        start, end, label, query = VoiceDatabase._parse_search_date_range("2026-05-05", "2026-05-06", "hi")
        assert label == "2026-05-05 to 2026-05-06"
        assert end - start == 2 * 86400
