from concurrent.futures import Future
from contextlib import closing
from threading import Event
from types import SimpleNamespace
from unittest.mock import Mock, call, patch

import pytest
from sqlalchemy import event
from sqlmodel import Session, SQLModel, create_engine

from lncrawl.commands.crawl.crawl import parse_chapter_ranges, select_chapter_ids
from lncrawl.context import ctx
from lncrawl.core.taskman import TaskManager
from lncrawl.dao import Chapter, ChapterImage, Novel, Volume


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


def test_download_queue_limits_pending_results_and_reports_errors(capsys):
    submitted = []

    def submit(item: int) -> Future[int]:
        submitted.append(item)
        future: Future[int] = Future()
        if item == 3:
            future.set_exception(ValueError("unavailable chapter"))
        else:
            future.set_result(item * 10)
        return future

    with patch.object(ctx.logger, "progress_bar", False), closing(TaskManager(workers=2)) as tasks:
        with closing(
            tasks.resolve_bounded(range(50), submit, desc="Chapters", unit=" c")
        ) as results:
            first = next(results)
            assert submitted == [0, 1, 2, 3]
            outcomes = {item: (value, failed) for item, value, failed in (first, *results)}

    assert outcomes == {
        item: (None, True) if item == 3 else (item * 10, False) for item in range(50)
    }
    assert "ValueError('unavailable chapter')" in capsys.readouterr().out


def test_download_queue_cancels_pending_work_without_losing_finished_errors():
    submitted: dict[int, Future[int]] = {}

    def submit(item: int) -> Future[int]:
        future: Future[int] = Future()
        submitted[item] = future
        if item == 0:
            future.set_result(10)
        return future

    with patch.object(ctx.logger, "progress_bar", False), closing(TaskManager(workers=2)) as tasks:
        with closing(
            tasks.resolve_bounded(range(50), submit, desc="Images", unit=" img")
        ) as results:
            assert next(results) == (0, 10, False)
            submitted[1].set_exception(ValueError("unavailable image"))
            tasks.signal.set()
            assert list(results) == [(1, None, True)]

    assert list(submitted) == [0, 1, 2, 3]
    assert submitted[2].cancelled() and submitted[3].cancelled()


@pytest.mark.parametrize("owns_crawler", [True, False])
def test_crawler_cleanup_preserves_signal_and_ownership(owns_crawler, monkeypatch):
    previous_signal = Event()
    signal = Event()
    crawler = SimpleNamespace(scraper=SimpleNamespace(signal=previous_signal), close=Mock())
    monkeypatch.setattr(ctx, "sources", SimpleNamespace(init_crawler=lambda _: crawler))

    with pytest.raises(ValueError, match="download failed"):
        with ctx.crawler.prepare_crawler(
            None, "https://example.com/novel", signal, None if owns_crawler else crawler
        ) as live:
            assert live.scraper.signal is signal
            raise ValueError("download failed")

    assert crawler.scraper.signal is previous_signal
    if owns_crawler:
        crawler.close.assert_called_once_with()
    else:
        crawler.close.assert_not_called()


def test_batched_image_lookup_uses_only_selected_committed_chapters(monkeypatch, tmp_path):
    engine = create_engine("sqlite://")
    monkeypatch.setattr(ctx, "db", SimpleNamespace(session=lambda: Session(engine)))
    monkeypatch.setattr(
        ctx,
        "files",
        SimpleNamespace(
            resolve=lambda path: tmp_path / path, exists=lambda path: (tmp_path / path).is_file()
        ),
    )
    chapter_ids = [f"chapter-{i}" for i in range(1001)]
    url = "https://example.com/novel"
    novel = Novel(id="novel", domain="example.com", url=url, title="Novel")
    chapters = [
        Chapter(id=chapter_id, novel_id=novel.id, serial=i, url=f"{url}/{i}", title=f"Chapter {i}")
        for i, chapter_id in enumerate(
            [chapter_ids[0], chapter_ids[500], chapter_ids[-1], "other"], 1
        )
    ]
    select_sizes = []

    @event.listens_for(engine, "before_cursor_execute")
    def record_select(_connection, _cursor, statement, parameters, _context, _executemany):
        if statement.startswith("SELECT"):
            select_sizes.append(len(parameters))

    try:
        # The Workspace spool does not include the desktop job or artifact tables.
        tables = [model.__table__ for model in (Novel, Volume, Chapter, ChapterImage)]
        SQLModel.metadata.create_all(engine, tables=tables)
        with ctx.db.session() as session:
            session.add(novel)
            session.add_all(chapters)
            session.commit()
            session.refresh(novel)
            for chapter in chapters:
                session.refresh(chapter)
        images = ctx.images
        for chapter in chapters:
            images.sync(chapter, {f"image-{chapter.serial}": f"{url}/image-{chapter.serial}"})

        select_sizes.clear()
        assert set(images.iter_ids_for_chapters(chapter_ids)) == {"image-1", "image-2", "image-3"}
        assert 0 < len(select_sizes) <= 3
        assert max(select_sizes) < 999

        removed_file = ctx.files.resolve(images.get("image-1").image_file)
        removed_file.parent.mkdir(parents=True)
        removed_file.write_bytes(b"existing image")
        chapter_file = ctx.files.resolve(chapters[0].content_file)
        chapter_file.parent.mkdir(parents=True)
        chapter_file.write_bytes(b"existing chapter")
        crawler = SimpleNamespace(scraper=SimpleNamespace(signal=None), tier="legacy", version=1)
        with patch("lncrawl.services.crawler.is_workspace", True):
            select_sizes.clear()
            saved = ctx.crawler.fetch_chapter(None, chapter_ids[0], custom=crawler, novel=novel)
            image = ctx.crawler.fetch_image(None, "image-1", custom=crawler, novel=novel)
            assert saved.id == chapter_ids[0] and image.id == "image-1"
            assert len(select_sizes) == 2
        images.sync(chapters[0], {})
        assert not removed_file.exists()
        assert set(images.iter_ids_for_chapters(chapter_ids)) == {"image-2", "image-3"}
    finally:
        engine.dispose()
