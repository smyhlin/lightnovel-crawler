from unittest.mock import patch
from urllib.parse import parse_qs, urlsplit

import pytest

from lncrawl.core import Novel, PageSoup
from lncrawl.exceptions import LNException
from sources.en.l.lightnovelheaven import LightNovelHeaven
from sources.en.l.lightnovelpuborg import LightNovelPubOrg
from sources.en.n.novellive import NovelLiveCrawler


def test_heaven_search_encodes_query_and_preserves_result_metadata():
    crawler = LightNovelHeaven()
    page = PageSoup.create("""
      <div class="c-tabs-item__content">
        <div class="tab-thumb"><img src="/placeholder.jpg" data-src="/cover.jpg"></div>
        <div class="post-title"><h3><a href="http://lightnovelheaven.com/series/solo-leveling/">Solo Leveling</a></h3></div>
        <div class="mg_alternative"><div class="summary-content">Solo Leveling, Other Name, 이름</div></div>
        <div class="mg_author"><a>A. Author</a><a>Second Author</a></div>
        <div class="mg_status"><div class="summary-content">Completed</div></div>
        <div class="latest-chap"><span class="chapter"><a>Chapter 270</a></span></div>
      </div>
      <div class="c-tabs-item__content"><div class="post-title"><h3><a href="/series/other/">Other</a></h3></div></div>
    """)
    try:
        with patch.object(crawler.scraper, "get_soup", return_value=page) as get_soup:
            first, sparse = list(crawler.search("Solo Leveling & more"))
        assert parse_qs(urlsplit(get_soup.call_args.args[0]).query) == {
            "s": ["Solo Leveling & more"],
            "post_type": ["wp-manga"],
        }
        assert first.url == "https://lightnovelheaven.com/series/solo-leveling/"
        assert first.info == "Chapter 270"
        assert first.metadata == {
            "latest_chapter": "Chapter 270",
            "alternative_names": ["Other Name", "이름"],
            "cover_url": "https://lightnovelheaven.com/cover.jpg",
            "author": "A. Author, Second Author",
            "status": "Completed",
        }
        assert sparse.title == "Other" and sparse.info == ""
    finally:
        crawler.close()


def test_heaven_reads_ajax_toc_metadata_and_cleans_chapters():
    crawler = LightNovelHeaven()
    crawler.initialize()
    novel = Novel(url="http://lightnovelheaven.com/series/solo-leveling/?source=test")
    page = PageSoup.create("""
      <div class="post-title"><h1>Solo Leveling</h1></div>
      <div class="summary_image"><a><img data-src="/cover.jpg"></a></div>
      <div class="author-content"><a href="/series-author/writer/">Writer</a></div>
      <div class="genres-content"><a rel="tag">Fantasy</a></div>
      <div class="post-content_item"><div class="summary-heading">Alternative</div><div class="summary-content">Solo Leveling, Alias</div></div>
      <div class="post-content_item"><div class="summary-heading">Status</div><div class="summary-content">Completed</div></div>
      <div class="description-summary"><h3><a href="https://lightnovelheaven.com">You are reading here</a></h3><p>Summary.</p></div>
      <div id="manga-chapters-holder" data-id="123"></div>
    """)
    toc = PageSoup.create("""<ul>
      <li class="wp-manga-chapter"><a href="/series/solo-leveling/chapter-3/"> Chapter 3 </a></li>
      <li class="wp-manga-chapter"><a href="/series/solo-leveling/chapter-2/"> Chapter 2 </a></li>
      <li class="wp-manga-chapter"><a href="/series/solo-leveling/chapter-1/"> Chapter 1 </a></li>
    </ul>""")
    body = PageSoup.create("""<div class="reading-content"><div class="text-left">
      <div class="code-block">ad</div><h3>Part one</h3><p>Real prose.</p>
      <p>Read latest chapters at lightnovelheaven.com</p><p>Translator: Alice</p>
    </div></div>""")
    try:
        with (
            patch.object(crawler.scraper, "get_soup", return_value=page),
            patch.object(crawler.scraper, "submit_form") as ajax,
            patch.object(crawler.scraper, "make_soup", return_value=toc),
        ):
            crawler.read_novel(novel)
        assert (
            ajax.call_args.args[0]
            == "https://lightnovelheaven.com/series/solo-leveling/ajax/chapters/"
        )
        assert novel.author == "Writer" and novel.tags == ["Fantasy"]
        assert novel.cover_url == "https://lightnovelheaven.com/cover.jpg"
        assert novel.alternative_names == ["Alias"] and novel.status == "Completed"
        assert "Summary." in novel.synopsis and "You are reading" not in novel.synopsis
        assert [ch.title for ch in novel.chapters] == ["Chapter 1", "Chapter 2", "Chapter 3"]
        assert novel.chapter_count == 3 and novel.latest_chapter == "Chapter 3"
        assert (
            novel.chapters[0].url == "https://lightnovelheaven.com/series/solo-leveling/chapter-1/"
        )
        with patch.object(crawler.scraper, "get_soup", return_value=body):
            crawler.download_chapter(novel.chapters[0])
        assert "Real prose." in novel.chapters[0].body
        assert (
            "Part one" in novel.chapters[0].body and "Translator: Alice" in novel.chapters[0].body
        )
        assert (
            "lightnovelheaven.com" not in novel.chapters[0].body
            and ">ad<" not in novel.chapters[0].body
        )
    finally:
        crawler.close()


def test_pub_search_keeps_latest_label_distinct_from_explicit_count():
    crawler = LightNovelPubOrg()
    payload = {
        "novels": [
            {
                "title": "Test",
                "slug": "test",
                "latest_chapter_number": 27,
                "chapters_count": 25,
                "cover_url": "http://cdn.example/cover.jpg",
                "author": "Writer",
                "status": "Ongoing",
            },
            {"title": "Sparse", "slug": "sparse"},
        ]
    }
    try:
        with patch.object(crawler.scraper, "get_json", return_value=payload) as request:
            first, sparse = list(crawler.search("A & B"))
        assert parse_qs(urlsplit(request.call_args.args[0]).query) == {
            "q": ["a & b"],
            "search_type": ["title"],
        }
        assert first.url == "https://lightnovelpub.org/novel/test/"
        assert first.metadata["chapters_count"] == 25
        assert first.metadata["latest_chapter"] == "Chapter 27"
        assert first.metadata["cover_url"] == "https://cdn.example/cover.jpg"
        assert sparse.metadata == {} and sparse.info == ""
    finally:
        crawler.close()


def test_pub_toc_from_reported_total_and_chapter_body():
    crawler = LightNovelPubOrg()
    novel = Novel(url="https://lightnovelpub.org/novel/test/?ref=search")
    page = PageSoup.create('<div class="novel-stats-grid"><span class="stat-value">3</span></div>')
    body = PageSoup.create(
        '<h1 class="chapter-title"> Chapter 1 <span>Beginning</span></h1>'
        '<div class="chapter-content"><p>Prose.</p><p>Advertisement</p></div>'
    )
    try:
        crawler.parse_toc(page, novel)
        assert [c.url for c in novel.chapters] == [
            f"https://lightnovelpub.org/novel/test/chapter/{i}/" for i in range(1, 4)
        ]
        with patch.object(crawler.scraper, "get_soup", return_value=body):
            crawler.download_chapter(novel.chapters[0])
        assert novel.chapters[0].title == "Chapter 1 Beginning"
        assert "Prose." in novel.chapters[0].body and "Advertisement" not in novel.chapters[0].body
        with pytest.raises(LNException):
            crawler.parse_toc(PageSoup.create('<div class="novel-stats-grid"></div>'), novel)
    finally:
        crawler.close()


def test_novellive_mirror_pagination_is_scoped_and_deduplicated():
    crawler = NovelLiveCrawler()
    novel = Novel(url="https://lightnovelpub.me/book/story/2?source=search")
    page = PageSoup.create("""<div class="m-newest2"><ul class="ul-list5">
      <li><a href="/book/story/chapter-1">Chapter 1</a></li>
      <li><a href="https://lightnovelpub.me/book/story/chapter-2">Chapter 2</a></li>
    </ul></div><a href="/book/story/2">2</a><a href="/book/unrelated/9999">other</a>""")
    page2 = PageSoup.create("""<div class="m-newest2"><ul class="ul-list5">
      <li><a href="/book/story/chapter-2">Chapter 2</a></li>
      <li><a href="/book/story/chapter-3">Chapter 3</a></li>
    </ul></div>""")
    try:
        assert crawler.build_novel_url(novel) == "https://novellive.app/book/story"
        with patch.object(crawler.scraper, "get_soup", return_value=page2) as request:
            crawler.parse_toc(page, novel)
        request.assert_called_once_with("https://novellive.app/book/story/2")
        assert [c.url for c in novel.chapters] == [
            f"https://novellive.app/book/story/chapter-{i}" for i in range(1, 4)
        ]
        assert novel.chapter_count == 3 and novel.latest_chapter == "Chapter 3"
    finally:
        crawler.close()
