from contextlib import closing
from unittest.mock import Mock, patch

import pytest

from lncrawl.core import Novel, PageSoup
from lncrawl.exceptions import LNException
from sources.en.n.novelbin import NovelbinCrawler
from sources.en.n.novelbin_cc import NovelbinCcCrawler


def test_novelbin_cc_native_search_does_not_invent_chapter_count():
    crawler = NovelbinCcCrawler()
    search = {
        "success": True,
        "hits": [
            {
                "articlename": "Voyager&#039;s Record",
                "author": "A. &amp; B.",
                "book_url": "/book/voyagers-record/",
                "url_slug": "voyagers-record",
                "fullflag": 1,
                "genres": ["Adventure"],
                "lastchapter": "Chapter 9.5: Afterword",
            },
        ],
    }
    with patch.object(crawler.scraper, "get_json", return_value=search) as fetch:
        [hit] = crawler.search("Voyager's Record")

    assert fetch.call_args.kwargs["params"] == {"keyword": "Voyager's Record"}
    assert hit.title == "Voyager's Record"
    assert hit.url == "https://novelbin.cc/book/voyagers-record/"
    assert hit.info == "Chapter 9.5: Afterword"
    assert hit.metadata["latest_chapter"] == "Chapter 9.5: Afterword"
    assert "chapters_count" not in hit.metadata
    assert hit.metadata["author"] == "A. & B."
    assert hit.metadata["cover_url"] == "https://novelbin.cc/files/image/voyagers-record.jpg"
    assert hit.metadata["status"] == "Completed"


def test_novelbin_cc_catalogue_uses_full_index_and_cleans_the_reader():
    crawler = NovelbinCcCrawler()
    origin = "https://novelbin.cc"
    book = origin + "/book/voyagers-record/"
    novel = Novel(url="http://novelbin.cc/book/voyagers-record/chapter-9-5#reader")
    pages = {
        book: PageSoup.create(
            '<meta property="og:novel:status" content="Completed">'
            '<div class="civic-cover-frame"><img src="/files/image/voyagers-record.jpg"></div>'
            '<section class="civic-detail-summary"><h1>Voyager’s Record</h1>'
            '<p class="civic-author">A. &amp; B.</p>'
            '<div class="civic-taxonomy-links"><a>Adventure</a></div></section>'
            '<div class="civic-synopsis"><p>Across the sea.</p></div>'
            '<div class="civic-tag-links"><a>#Adventure</a><a>#Fantasy</a></div>'
            '<dl class="civic-fact-grid"><div><dt>Chapters</dt><dd>3</dd></div></dl>'
            '<ol class="civic-chapter-ledger">'
            '<li><a href="/book/voyagers-record/chapter-0"><span>001</span>'
            "<strong>Prologue</strong></a></li></ol>"
        ),
        book + "chapter-9-5": PageSoup.create(
            '<div id="chr-content"><p>Before <em>the end</em>.</p>'
            '<div data-ad-slot="inline"><p>Promotion</p></div>'
            "<p>Read more chapters at novelbin.cc.</p>"
            "<p>Author’s note: thank you for reading.</p></div>"
            "<nav>Next Chapter</nav>"
        ),
    }
    toc = {
        "success": True,
        "chapters": [
            {"index": 3, "title": "Afterword &amp; Notes", "url": book + "chapter-9-5"},
            {"index": 1, "title": "Prologue", "url": "/book/voyagers-record/chapter-0"},
            {"index": 2, "title": "Homeward", "url": "/book/voyagers-record/chapter-9"},
        ],
    }
    with (
        patch.object(crawler.scraper, "get_soup", side_effect=pages.__getitem__),
        patch.object(crawler.scraper, "get_json", return_value=toc),
    ):
        crawler.read_novel(novel)
        crawler.download_chapter(novel.chapters[-1])

    assert novel.url == book
    assert novel.title == "Voyager’s Record"
    assert novel.cover_url == origin + "/files/image/voyagers-record.jpg"
    assert novel.author == "A. & B."
    assert novel.tags == ["Adventure", "Fantasy"]
    assert "Across the sea." in novel.synopsis
    assert novel.status == "Completed"
    assert novel.chapter_count == 3
    assert [(ch.id, ch.title, ch.url) for ch in novel.chapters] == [
        (1, "Prologue", book + "chapter-0"),
        (2, "Homeward", book + "chapter-9"),
        (3, "Afterword & Notes", book + "chapter-9-5"),
    ]
    assert novel.chapters[-1].body == (
        "<p>Before <em>the end</em>.</p><p>Author’s note: thank you for reading.</p>"
    )


def test_novelbin_cc_does_not_publish_a_truncated_catalogue():
    crawler = NovelbinCcCrawler()
    novel = Novel(url="https://novelbin.cc/book/voyagers-record/")
    page = PageSoup.create(
        '<section class="civic-detail-summary"><h1>Voyager’s Record</h1></section>'
        '<dl class="civic-fact-grid"><div><dt>Chapters</dt><dd>1,002</dd></div></dl>'
    )
    toc = {
        "success": True,
        "chapters": [{"index": 1, "title": "Prologue", "url": novel.url + "chapter-0"}],
    }
    with (
        patch.object(crawler.scraper, "get_soup", return_value=page),
        patch.object(crawler.scraper, "get_json", return_value=toc),
        pytest.raises(LNException, match="Failed to parse chapter list") as error,
    ):
        crawler.read_novel(novel)
    assert "expected 1002, found 1" in str(error.value.__cause__)
    assert not novel.chapters


def test_legacy_novelbin_me_uses_slug_archive_not_preview_or_theme_options():
    book = "https://novelbin.me/novel-book/voyagers-record"
    novel = Novel(url=book + "#list-chapter")
    search = PageSoup.create(
        '<div id="list-page"><div class="row"><img class="cover" src="//novelbin.me/book.jpg">'
        '<h3 class="novel-title"><a href="/novel-book/voyagers-record">Voyager’s Record</a></h3>'
        '<span class="author">A. &amp; B.</span><a class="chapter">'
        '<span class="s1">3 Chapters</span><span class="s2">Ongoing</span></a>'
        '<div class="text-info"><a href="/novel-book/voyagers-record/chapter-10">'
        "<span>Chapter 10: Finale</span></a></div></div></div>"
    )
    page = PageSoup.create(
        '<h3 class="title">Voyager’s Record</h3><div id="rating" data-novel-id="voyagers-record"></div>'
        '<ul class="list-chapter"><li><a href="/novel-book/voyagers-record/chapter-1">'
        "Sample only</a></li></ul>"
    )
    archive = PageSoup.create(
        '<ul class="list-chapter"><li><a href="/novel-book/voyagers-record/chapter-1" '
        'title="Chapter 1: Start">Start</a></li></ul>'
        '<ul class="list-chapter"><li><a href="http://novelbin.me/novel-book/voyagers-record/chapter-2">'
        'Second</a></li></ul><select><option value="red">Red theme</option>'
        '<option value="/novel-book/voyagers-record/chapter-10">Chapter 10: Finale</option></select>'
    )
    pages = {
        "https://novelbin.me/search?keyword=Voyager": search,
        book: page,
        "https://novelbin.me/ajax/chapter-archive?novelId=voyagers-record": archive,
    }
    # Replay the retired host without adding it back to the supported catalog.
    scraper = Mock(origin="https://novelbin.me/")
    scraper.get_soup.side_effect = pages.__getitem__
    with closing(NovelbinCrawler(scraper=scraper)) as crawler:
        [hit] = crawler.search("Voyager")
        crawler.read_novel(novel)

    assert hit.url == book
    assert hit.metadata["chapters_count"] == 3
    assert hit.metadata["latest_chapter"] == "Chapter 10: Finale"
    assert hit.metadata["cover_url"] == "https://novelbin.me/book.jpg"
    assert [(ch.title, ch.url) for ch in novel.chapters] == [
        ("Chapter 1: Start", book + "/chapter-1"),
        ("Second", book + "/chapter-2"),
        ("Chapter 10: Finale", book + "/chapter-10"),
    ]
