from types import SimpleNamespace
from unittest.mock import call, patch

import pytest

from lncrawl.commands.crawl.crawl import parse_chapter_ranges, select_chapter_ids


def test_selection_merges_and_sorts_overlaps_and_whitespace():
    assert parse_chapter_ranges(" 7, 003 - 5, 1, 4-6, 1 ") == [(1, 1), (3, 7)]


def test_selection_limit_counts_unique_chapters():
    assert parse_chapter_ranges("1-20000,100-20000") == [(1, 20000)]
    with pytest.raises(ValueError):
        parse_chapter_ranges("1-20000,20001")


@pytest.mark.parametrize("selection", [
    "", "1,", ",1", "1,,2", "0", "2-1", "1-100001", "100001",
    "1-", "-1", "1 - -2", "1 2", "１", "1\u00a0,2", "9" * 2049,
])
def test_selection_rejects_invalid_input(selection):
    with pytest.raises(ValueError):
        parse_chapter_ranges(selection)


def test_selection_maps_positions_in_grouped_order():
    novel = SimpleNamespace(id="novel", chapter_count=10)
    with patch("lncrawl.commands.crawl.crawl.ctx.chapters") as chapters:
        chapters.list_ids.side_effect = [["one"], ["three", "four", "five"]]
        assert select_chapter_ids(novel, parse_chapter_ranges("3-5,1,4")) == [
            "one", "three", "four", "five"
        ]
        assert chapters.list_ids.call_args_list == [
            call(novel_id="novel", offset=0, limit=1),
            call(novel_id="novel", offset=2, limit=3),
        ]


def test_selection_rejects_out_of_toc_and_short_query():
    novel = SimpleNamespace(id="novel", chapter_count=3)
    with patch("lncrawl.commands.crawl.crawl.ctx.chapters") as chapters:
        with pytest.raises(ValueError):
            select_chapter_ids(novel, [(4, 4)])
        chapters.list_ids.assert_not_called()
        chapters.list_ids.return_value = ["one"]
        with pytest.raises(ValueError):
            select_chapter_ids(novel, [(1, 2)])
