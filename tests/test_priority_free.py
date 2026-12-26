from concurrent.futures import Future
from unittest.mock import patch
from urllib.parse import parse_qs, urlsplit

import pytest

from lncrawl.core import Chapter, Novel, PageSoup
from lncrawl.exceptions import LNException
from sources.en.f.freewebnovel import FreewebnovelCrawler


def _card(book, latest, latest_title, count, cover="/cover.jpg", prefix=""):
    return (
        '<div class="li-row"><div class="li"><div class="con">'
        f'<div class="pic"><img src="{cover}"></div><div class="txt">'
        f'<h3><a href="{book}">A Novel</a></h3>'
        f'<a class="chapter" href="{latest}" title="{latest_title}">'
        f"{prefix}{count} Chapters</a></div></div></div></div>"
    )


@pytest.mark.parametrize(
    ("origin", "book", "search_param", "latest", "latest_title", "expected_latest"),
    [
        (
            "https://freewebnovel.com/",
            "/novel/a",
            "keyword",
            "/novel/a/chapter-6",
            "Chapter 6: End",
            "Chapter 6: End",
        ),
        (
            "https://freewebnovel.org/",
            "/free-novel/a",
            "searchkey",
            "/free-novel/a/chapter-6",
            "Chapter 6: End",
            "Chapter 6: End",
        ),
        (
            "https://freewebnovel.net/",
            "/a.html",
            "keyword",
            "/a/chapter-6-end.html",
            "6 Chapters",
            "Chapter 6",
        ),
    ],
)
def test_search_returns_metadata_for_each_mirror(
    origin, book, search_param, latest, latest_title, expected_latest
):
    crawler = FreewebnovelCrawler(origin=origin)
    page = PageSoup.create(
        '<div class="col-content"><div class="ss-custom">'
        + _card(book, latest, latest_title, 6, prefix="Full")
        + "</div></div>"
    )
    try:
        with patch.object(crawler.scraper, "get_soup", return_value=page) as fetch:
            [result] = crawler.search("A Novel")
        assert parse_qs(urlsplit(fetch.call_args.args[0]).query) == {search_param: ["A Novel"]}
        assert result.url == origin.rstrip("/") + book
        assert result.metadata == {
            "alternative_names": [],
            "cover_url": origin + "cover.jpg",
            "chapters_count": 6,
            "latest_chapter": expected_latest,
            "status": "Completed",
        }
    finally:
        crawler.close()


def test_search_follows_next_pages_without_duplicates():
    crawler = FreewebnovelCrawler()
    card = _card("/novel/a", "/novel/a/chapter-1", "Chapter 1", 1)
    second = _card("/novel/b", "/novel/b/chapter-2", "Chapter 2", 2)
    pages = [
        PageSoup.create(
            '<div class="col-content"><div class="ss-custom">'
            + card
            + '</div></div><a href="/search?keyword=Novel&amp;page=2">&gt;&gt;</a>'
        ),
        PageSoup.create(
            '<div class="col-content"><div class="ss-custom">' + card + second + "</div></div>"
        ),
    ]
    try:
        with patch.object(crawler.scraper, "get_soup", side_effect=pages) as fetch:
            hits = list(crawler.search("Novel"))
        assert [hit.url for hit in hits] == [
            "https://freewebnovel.com/novel/a",
            "https://freewebnovel.com/novel/b",
        ]
        assert "page=2" in fetch.call_args_list[1].args[0]
    finally:
        crawler.close()


def _chapter(number, prefix="/novel/a"):
    return f'<li><a href="{prefix}/chapter-{number}" title="Chapter {number}">Chapter {number}</a></li>'


class _Response:
    def __init__(self, payload):
        self.payload = payload

    def json(self):
        return self.payload


def _immediate_task(func, *, url):
    future = Future()
    try:
        future.set_result(func(url))
    except Exception as exc:
        future.set_exception(exc)
    return future


def test_metadata_and_complete_large_com_toc_in_page_order():
    crawler = FreewebnovelCrawler()
    novel = Novel(url="http://www.freewebnovel.com/novel/a?tracking=yes")
    page = PageSoup.create(
        '<div id="indexListPage" data-page-size="40" data-total-page="6" '
        'data-total-chapters="201" data-current-page="1">'
        '<div class="m-imgtxt"><img src="https://freewebnovel.com/cover.jpg">'
        '<a href="/author/Alice">Alice</a><a href="/genre/Fantasy">Fantasy</a>'
        '<div><span title="Status"></span><div class="right">OnGoing</div></div></div>'
        '<div class="m-desc"><h1 class="tit">A Novel</h1>'
        '<div class="txt"><div class="inner"><p>The whole summary.</p></div></div></div>'
        '<ul id="idData">' + "".join(_chapter(n) for n in range(1, 41)) + "</ul></div>"
    )

    def get(url):
        query = parse_qs(urlsplit(url).query)
        page_no, size = int(query["page"][0]), int(query["pageSize"][0])
        assert size == 200
        first, last = (1, 200) if page_no == 1 else (201, 201)
        return _Response(
            {
                "code": 200,
                "page": page_no,
                "pageSize": size,
                "html": "".join(_chapter(n) for n in range(first, last + 1)),
            }
        )

    try:
        with (
            patch.object(crawler.scraper, "get_soup", return_value=page),
            patch.object(crawler.scraper, "get", side_effect=get),
            patch.object(crawler.taskman, "submit_task", side_effect=_immediate_task),
        ):
            crawler.read_novel(novel)
        assert novel.url == "https://freewebnovel.com/novel/a"
        assert novel.title == "A Novel"
        assert novel.author == "Alice"
        assert novel.cover_url == "https://freewebnovel.com/cover.jpg"
        assert novel.tags == ["Fantasy"]
        assert "whole summary" in novel.synopsis
        assert novel.status == "Ongoing"
        assert novel.chapters_count == 201
        assert novel.chapters[0].url == "https://freewebnovel.com/novel/a/chapter-1"
        assert novel.chapters[-1].url == "https://freewebnovel.com/novel/a/chapter-201"
        assert novel.latest_chapter == "Chapter 201"
    finally:
        crawler.close()


def test_org_inline_pager_and_net_api_preserve_all_chapters():
    for origin, book, pager, endpoint in [
        (
            "https://freewebnovel.org/",
            "/free-novel/a",
            "<script>window.chapterPagination = {currentPage: 1, pageSize: 2, totalPage: 2, totalChapters: 3}</script>",
            "/free-novel/a",
        ),
        (
            "https://freewebnovel.net/",
            "/a.html",
            '<div id="list-chapter" data-novel-id="42" data-current-page="1" data-page-size="2" data-total-page="2" data-total-chapters="3" data-list-url="/ajax-chapter-list"></div>',
            "/ajax-chapter-list",
        ),
    ]:
        crawler = FreewebnovelCrawler(origin=origin)
        prefix = "/free-novel/a" if origin.endswith(".org/") else "/a"
        novel = Novel(url=origin.rstrip("/") + book)
        page = PageSoup.create(
            pager + '<ul id="idData">' + _chapter(1, prefix) + _chapter(2, prefix) + "</ul>"
        )
        requests = []

        def get(url):
            requests.append(url)
            parsed = urlsplit(url)
            assert parsed.path == endpoint
            query = parse_qs(parsed.query)
            number, size = int(query["page"][0]), int(query["pageSize"][0])
            if origin.endswith(".org/"):
                assert query["ajax"] == ["chapters"]
                assert size == 200 and number == 1
                html = "".join(_chapter(n, prefix) for n in range(1, 4))
            else:
                assert query["novelId"] == ["42"]
                assert size == 2 and number == 2
                html = _chapter(3, prefix)
            return _Response({"code": 200, "page": number, "pageSize": size, "html": html})

        try:
            with (
                patch.object(crawler.scraper, "get", side_effect=get),
                patch.object(crawler.taskman, "submit_task", side_effect=_immediate_task),
            ):
                chapters = [
                    crawler.parse_chapter_item(tag, n)
                    for n, tag in enumerate(crawler.select_chapter_tags(page, novel), 1)
                ]
            assert [chapter.title for chapter in chapters] == [
                "Chapter 1",
                "Chapter 2",
                "Chapter 3",
            ]
            assert len(requests) == 1
        finally:
            crawler.close()


def test_truncated_catalog_fails_instead_of_returning_partial_book():
    crawler = FreewebnovelCrawler()
    page = PageSoup.create(
        '<div id="indexListPage" data-page-size="2" data-total-page="2" data-total-chapters="3"></div>'
    )
    novel = Novel(url="https://freewebnovel.com/novel/a")
    try:
        with (
            patch.object(crawler.scraper, "get", return_value=_Response({"html": _chapter(1)})),
            patch.object(crawler.taskman, "submit_task", side_effect=_immediate_task),
        ):
            with pytest.raises(LNException, match="Incomplete chapter list"):
                list(crawler.select_chapter_tags(page, novel))
    finally:
        crawler.close()


@pytest.mark.parametrize("container", ["article", "chapter-content"])
def test_chapter_removes_ads_without_losing_story(container):
    crawler = FreewebnovelCrawler()
    crawler.initialize()
    chapter = Chapter(id=1, url="http://www.freewebnovel.com/novel/a/chapter-1")
    page = PageSoup.create(
        '<div class="m-read"><div class="top"><span class="chapter">Chapter 1</span></div>'
        f'<div id="{container}"><h4>Chapter 1</h4><p>First story paragraph.</p>'
        '<div class="reader-ad-skip"><p>Ad placement text</p></div>'
        "<subtxt>Hidden injected text</subtxt><p>Visit freewebnovel.com</p>"
        "<p>He reads freewebnovel.com as part of the story.</p>"
        "<p>Translator: Alice</p><p>The real final paragraph.</p></div>"
        '<div class="reader-ad-skip">Outside advertisement</div></div>'
    )
    try:
        with patch.object(crawler.scraper, "get_soup", return_value=page) as fetch:
            crawler.download_chapter(chapter)
        assert fetch.call_args.args[0] == "https://freewebnovel.com/novel/a/chapter-1"
        assert "First story paragraph." in chapter.body
        assert "He reads freewebnovel.com as part of the story." in chapter.body
        assert "Translator: Alice" in chapter.body
        assert "The real final paragraph." in chapter.body
        assert "Ad placement text" not in chapter.body
        assert "Hidden injected text" not in chapter.body
        assert "Visit freewebnovel.com" not in chapter.body
        assert "Outside advertisement" not in chapter.body
        assert "Chapter 1" not in chapter.body
    finally:
        crawler.close()


def test_bounded_toc_caps_inflight_when_earliest_page_is_delayed():
    from threading import Event, Lock

    crawler = FreewebnovelCrawler(origin="https://freewebnovel.net/")
    crawler.taskman.init_executor(2)  # window = 4
    novel = Novel(url="https://freewebnovel.net/a.html")
    total_pages = 20
    landing = PageSoup.create(
        f'<div id="list-chapter" data-novel-id="42" data-current-page="1" '
        f'data-page-size="2" data-total-page="{total_pages}" '
        f'data-total-chapters="{total_pages * 2}" data-list-url="/ajax-chapter-list"></div>'
        '<ul id="idData">' + _chapter(1, "/a") + _chapter(2, "/a") + "</ul>"
    )

    page2_started = Event()
    release_page2 = Event()
    lock = Lock()
    submitted_pages = []
    inflight = set()
    max_inflight = 0
    out_of_order_done = []

    def fake_get(url):
        p = int(parse_qs(urlsplit(url).query)["page"][0])
        if p == 2:
            page2_started.set()
            assert release_page2.wait(timeout=5)
        else:
            if p in (3, 4, 5):
                out_of_order_done.append(p)
        c1, c2 = 2 * p - 1, 2 * p
        return _Response(
            {
                "code": 200,
                "page": p,
                "pageSize": 2,
                "html": _chapter(c1, "/a") + _chapter(c2, "/a"),
            }
        )

    orig_submit = crawler.taskman.submit_task

    def tracking_submit(fn, *args, **kwargs):
        nonlocal max_inflight
        p = int(parse_qs(urlsplit(kwargs["url"]).query)["page"][0])
        with lock:
            submitted_pages.append(p)
            inflight.add(p)
            max_inflight = max(max_inflight, len(inflight))
        return orig_submit(fn, *args, **kwargs)

    # Release page 2 only after pages 3..5 have had a chance to finish out of order.
    from threading import Thread

    def releaser():
        assert page2_started.wait(timeout=5)
        # Wait until initial window (pages 2, 3, 4, 5) is filled and page 3 completes.
        import time

        deadline = time.monotonic() + 5
        while time.monotonic() < deadline:
            with lock:
                if len(submitted_pages) >= 4 and 3 in out_of_order_done:
                    break
            time.sleep(0.01)
        # While page 2 is still blocked, no page beyond the 4-entry window may be scheduled!
        with lock:
            assert submitted_pages == [2, 3, 4, 5]
        release_page2.set()

    t = Thread(target=releaser, daemon=True)
    t.start()
    try:
        with (
            patch.object(crawler.scraper, "get", side_effect=fake_get),
            patch.object(crawler.taskman, "submit_task", side_effect=tracking_submit),
        ):
            chapters = []
            for n, tag in enumerate(crawler.select_chapter_tags(landing, novel), 1):
                # Mark page consumed once its second chapter is yielded (or track via submit window)
                chapters.append(crawler.parse_chapter_item(tag, n))
                if n > 2 and n % 2 == 0:
                    with lock:
                        inflight.discard(n // 2)
        t.join(timeout=5)
        assert max_inflight <= 4
        assert len(submitted_pages) == total_pages - 1  # landing page 1 never re-fetched
        assert [c.title for c in chapters] == [
            f"Chapter {i}" for i in range(1, total_pages * 2 + 1)
        ]
    finally:
        release_page2.set()
        crawler.close()


@pytest.mark.parametrize(
    "mode,match",
    [
        ("malformed", "Malformed chapter list page 2"),
        ("drift", "pagination changed at page 2"),
        ("duplicate", "repeated chapters"),
        ("duplicate_known", "repeated chapters"),
        ("duplicate_rendered", "repeated chapters"),
        ("cancel", ""),
    ],
)
def test_bounded_toc_stops_scheduling_on_errors_drift_duplicates_or_cancel(mode, match):
    from lncrawl.exceptions import AbortedException

    crawler = FreewebnovelCrawler(origin="https://freewebnovel.net/")
    crawler.taskman.init_executor(1)  # window = 2
    novel = Novel(url="https://freewebnovel.net/a.html")
    total_chapters = 0 if mode == "duplicate" else 40
    current_page = 2 if mode == "duplicate_rendered" else 1
    landing = PageSoup.create(
        f'<div id="list-chapter" data-novel-id="42" data-current-page="{current_page}" '
        f'data-page-size="2" data-total-page="20" '
        f'data-total-chapters="{total_chapters}" data-list-url="/ajax-chapter-list"></div>'
        '<ul id="idData">' + _chapter(1, "/a") + _chapter(2, "/a") + "</ul>"
    )
    requested = []

    class _BadResp:
        def json(self):
            raise ValueError("not json")

    def fake_get(url):
        p = int(parse_qs(urlsplit(url).query)["page"][0])
        requested.append(p)
        if mode == "malformed" and p == 2:
            return _BadResp()
        if mode == "drift" and p == 2:
            return _Response(
                {"code": 200, "page": 2, "pageSize": 2, "totalPage": 21, "html": _chapter(3, "/a")}
            )
        if mode.startswith("duplicate") and p in (1, 2):
            return _Response(
                {
                    "code": 200,
                    "page": p,
                    "pageSize": 2,
                    "html": _chapter(1, "/a") + _chapter(2, "/a"),
                }
            )
        if mode == "cancel" and p == 2:
            crawler.taskman.signal.set()
        return _Response({"code": 200, "page": p, "pageSize": 2, "html": _chapter(2 * p - 1, "/a")})

    try:
        with (
            patch.object(crawler.scraper, "get", side_effect=fake_get),
            patch.object(crawler.taskman, "submit_task", side_effect=_immediate_task),
        ):
            if mode == "cancel":
                with pytest.raises(AbortedException):
                    list(crawler.select_chapter_tags(landing, novel))
            else:
                with pytest.raises(LNException, match=match):
                    list(crawler.select_chapter_tags(landing, novel))
        assert len(requested) <= 2  # no refill after the initial window
    finally:
        crawler.close()
