from concurrent.futures import Future
from unittest.mock import patch

import pytest

from lncrawl.core import Chapter, Novel, PageSoup
from lncrawl.exceptions import LNException
from sources.en.f.freewebnovel import FreewebnovelCrawler
from sources.en.n.novelfull import NovelFullCrawler
from sources.en.n.novelphoenix import NovelPhoenixCrawler


def test_novelphoenix_collects_every_chapter_page_in_order():
    crawler = NovelPhoenixCrawler()
    novel = Novel(url="https://novelphoenix.com/novel/book")
    first = PageSoup.create(
        '<select aria-label="Chapter range"><option>1</option><option>2</option></select><ul class="chapter-list"><li><a href="/1">Chapter 1</a></li></ul>'
    )
    second = PageSoup.create('<ul class="chapter-list"><li><a href="/2">Chapter 2</a></li></ul>')
    try:
        with patch.object(crawler.scraper, "get_soup", side_effect=[first, second]):
            links = list(crawler.select_chapter_tags(first, novel))
        assert [link.get("href") for link in links] == ["/1", "/2"]
    finally:
        crawler.close()


def test_novelfull_html_book_keeps_metadata_and_toc_order():
    crawler = NovelFullCrawler(origin="http://novelfull.com/")
    novel = Novel(url="http://novelfull.com/book.html?page=2")
    first = PageSoup.create(
        """<h3 class="title">A Novel</h3><div class="book"><img src="/cover.webp"></div>
        <div class="info">
          <div><h3>Author:</h3><a href="/author/Writer">Writer</a></div>
          <div><h3>Alternative names:</h3>Another Name, 別名</div>
          <div><h3>Genre:</h3><a href="/genre/Fantasy">Fantasy</a></div>
          <div><h3>Status:</h3><a href="/status/Completed">Completed</a></div>
        </div>
        <div class="desc-text"><p>A synopsis.</p></div>
        <ul class="l-chapters"><li><a href="/extra">Latest Chapter 30</a></li></ul>
        <div id="list-chapter"><input id="total-page" value="2">
          <ul class="list-chapter"><li><a href="/prologue">Prologue</a></li></ul>
          <ul class="list-chapter"><li><a href="/20" title="Chapter 20: A Full Title">20</a></li></ul>
        </div>"""
    )
    second = PageSoup.create(
        '<div id="list-chapter"><ul class="list-chapter"><li><a href="/2">Side story 2</a></li></ul></div>'
    )
    try:
        with patch.object(crawler.scraper, "get_soup", side_effect=[first, second]) as fetch:
            crawler.read_novel(novel)
        assert [call.args[0] for call in fetch.call_args_list] == [
            "https://novelfull.com/book.html",
            "https://novelfull.com/book.html?page=2",
        ]
        assert novel.title == "A Novel"
        assert novel.author == "Writer"
        assert novel.cover_url == "https://novelfull.com/cover.webp"
        assert novel.tags == ["Fantasy"]
        assert novel.alternative_names == ["Another Name", "別名"]
        assert novel.status == "Completed"
        assert "A synopsis." in novel.synopsis
        assert [(chapter.title, chapter.url) for chapter in novel.chapters] == [
            ("Prologue", "https://novelfull.com/prologue"),
            ("Chapter 20: A Full Title", "https://novelfull.com/20"),
            ("Side story 2", "https://novelfull.com/2"),
        ]
    finally:
        crawler.close()


def test_novelfull_html_rejects_a_repeated_page():
    crawler = NovelFullCrawler()
    novel = Novel(url="https://novelfull.com/book.html")
    page = PageSoup.create(
        """<div id="list-chapter"><input id="total-page" value="2">
        <ul class="list-chapter"><li><a href="/1">Chapter 1</a></li></ul></div>"""
    )
    try:
        with patch.object(crawler.scraper, "get_soup", return_value=page):
            with pytest.raises(LNException, match="repeated a chapter"):
                list(crawler.select_chapter_tags(page, novel))
    finally:
        crawler.close()


@pytest.mark.parametrize("total", [2, 3])
def test_novelfull_mirror_uses_ordered_pages_and_validates_total(total):
    crawler = NovelFullCrawler(origin="https://novelfull.net/")
    novel = Novel(url="https://novelfull.net/book.html")
    page = PageSoup.create(
        f'''<div id="list-chapter" data-novel-id="1" data-list-url="/ajax"
           data-current-page="1" data-total-page="2" data-total-chapters="{total}">
           <ul id="idData"><li><a class="con" href="/1">Chapter 1</a></li></ul></div>'''
    )
    response = {
        "page": 2,
        "totalPage": 2,
        "totalChapters": total,
        "html": '<li><a class="con" href="/2">Chapter 2</a></li>',
    }
    try:
        with patch.object(crawler.scraper, "get_json", return_value=response) as fetch:
            if total == 2:
                links = list(crawler.select_chapter_tags(page, novel))
                assert [link.get("href") for link in links] == ["/1", "/2"]
            else:
                with pytest.raises(LNException, match="expected 3 chapters, found 2"):
                    list(crawler.select_chapter_tags(page, novel))
        fetch.assert_called_once_with("https://novelfull.net/ajax?novelId=1&page=2")
    finally:
        crawler.close()


def test_novelfull_search_does_not_confuse_latest_number_with_count():
    crawler = NovelFullCrawler(origin="http://novelfull.com/")
    page = PageSoup.create(
        """<div id="list-page">
        <div class="row">
          <img class="cover" src="/first.webp">
          <h3 class="truyen-title"><a href="/book.html" title="A Novel">A Novel</a></h3>
          <span class="author">Writer</span>
          <div class="text-info"><a href="/book/chapter-359.html">Chapter 359</a></div>
        </div>
        <div class="li"><div class="txt">
          <h3 class="tit"><a href="/another.html">Another Novel</a></h3>
          <a class="chapter" href="/another/chapter-359.html">
            <span class="s2">Full</span> <span class="s1">358 Chapters</span>
          </a>
        </div></div></div>"""
    )
    try:
        with patch.object(crawler.scraper, "get_soup", return_value=page) as fetch:
            first, second = crawler.search("A Novel")
        fetch.assert_called_once_with("https://novelfull.com/search?keyword=A+Novel")
        assert (first.title, first.url, first.info) == (
            "A Novel",
            "https://novelfull.com/book.html",
            "Chapter 359",
        )
        assert first.metadata == {
            "cover_url": "https://novelfull.com/first.webp",
            "author": "Writer",
            "latest_chapter": "Chapter 359",
        }
        assert second.metadata == {"chapters_count": 358, "status": "Completed"}
    finally:
        crawler.close()


def test_novelfull_chapter_removes_ad_slot_without_dropping_story_or_credits():
    crawler = NovelFullCrawler()
    chapter = Chapter(id=1, url="http://novelfull.com/book/chapter-1.html")
    page = PageSoup.create(
        """<div id="chapter-content">
           <div align="left">A line of story</div><p>Translator: A Name</p>
           <div class="fwn-slot-host" data-ad-slot="chapter_mid">
             <p>Advertisement payload</p><ins></ins>
           </div>
           <p>A second line of story</p>
        </div>"""
    )
    try:
        with patch.object(crawler.scraper, "get_soup", return_value=page) as fetch:
            crawler.download_chapter(chapter)
        fetch.assert_called_once_with("https://novelfull.com/book/chapter-1.html")
        assert "A line of story" in chapter.body
        assert "Translator: A Name" in chapter.body
        assert "A second line of story" in chapter.body
        assert "Advertisement payload" not in chapter.body
    finally:
        crawler.close()


def test_freewebnovel_collects_results_in_page_order():
    crawler = FreewebnovelCrawler()
    novel = Novel(url="https://freewebnovel.com/book")
    page = PageSoup.create(
        "<script>window.chapterPagination = {totalPage: 2, pageSize: 1}</script>"
    )

    class Response:
        def __init__(self, number):
            self.number = number

        def json(self):
            return {"html": f'<a href="/{self.number}">Chapter {self.number}</a>'}

    futures = []
    for number in (1, 2):
        future = Future()
        future.set_result(Response(number))
        futures.append(future)
    try:
        with patch.object(crawler.taskman, "submit_task", side_effect=futures):
            links = list(crawler.select_chapter_tags(page, novel))
        assert [link.get("href") for link in links] == ["/1", "/2"]
    finally:
        crawler.close()
