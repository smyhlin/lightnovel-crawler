from unittest.mock import call, patch

from lncrawl.core import Chapter, Novel, PageSoup
from sources.en.c.chrysanthemumgarden import ChrysanthemumGarden
from sources.en.f.fenrirealm import FenriRealm
from sources.en.n.novelarrow import NovelArrowCrawler
from sources.en.n.novelfire import NovelFireCrawler
from sources.en.n.novelhall import NovelHallCrawler
from sources.multi.wattpad import WattpadCrawler
from sources.multi.wtrlab import WtrLab


def test_chrysanthemum_extracts_clean_chapter_titles():
    crawler = ChrysanthemumGarden()
    soup = PageSoup.create(
        '<h1 class="novel-title"><span class="junk">x</span>Title</h1>'
        '<div id="translated-chapters">'
        '<a class="chapter-item" href="/ch-1">'
        '<span class="chapter-item-number">Chapter 1</span>'
        '<span class="chapter-item-name">The Start</span></a></div>'
    )
    with patch.object(crawler, "get_soup", return_value=soup):
        crawler.read_novel_info()
    assert [ch.title for ch in crawler.chapters] == ["Chapter 1 The Start"]


def test_wattpad_extracts_synopsis():
    crawler = WattpadCrawler()
    with (
        patch.object(crawler, "get_response") as get_response,
        patch("re.compile") as compile_pattern,
    ):
        compile_pattern.return_value.search.return_value.group.return_value = "123"
        get_response.return_value.json.return_value = {
            "title": "Title",
            "cover": "cover.jpg",
            "user": {"name": "Author"},
            "description": "Story summary",
            "parts": [],
        }
        crawler.read_novel_info()
    assert crawler.novel_synopsis == "Story summary"


def test_fenrirealm_filters_locked_chapters_and_strips_hidden_elements():
    crawler = FenriRealm()
    novel_script = 'seriesData:{title:"Title",cover:"storage/cover.jpg",description:"Desc",tags:[{name:"Fantasy"}]}'
    with (
        patch.object(
            crawler, "get_soup", return_value=PageSoup.create(f"<script>{novel_script}</script>")
        ),
        patch.object(
            crawler,
            "get_response",
            return_value=type(
                "R",
                (),
                {
                    "text": '[{"number": 1, "id": 10, "url": "/ch1", "title": "Free", "locked": {"price": 0}}, '
                    '{"number": 2, "id": 20, "url": "/ch2", "title": "Paid", "locked": {"price": 10}}]'
                },
            )(),
        ),
    ):
        crawler.read_novel_info()
    assert [ch.title.strip() for ch in crawler.chapters] == ["- Free"]

    chapter_soup = PageSoup.create(
        '<div id="reader-area-1"><style>.bad{}</style><p>Real text</p><span aria-hidden="true">watermark</span></div>'
    )
    with patch.object(crawler, "get_soup", return_value=chapter_soup):
        body = crawler.download_chapter_body(Chapter(id=1, url="https://fenrirealm.com/ch1"))
    assert "Real text" in body
    assert "watermark" not in body


def test_wtrlab_uses_raw_id_and_post_for_chapter_download():
    crawler = WtrLab()
    chapter = Chapter(id=1, url="https://wtr-lab.com/ch1", order=1, chapter_id="cid", raw_id=123)
    with (
        patch.object(
            crawler,
            "post_json",
            return_value={"success": True, "data": {"data": {"body": "enc"}}},
        ) as post_json,
        patch.object(crawler, "decrypt_body", return_value=["Line 1"]),
    ):
        body = crawler.download_chapter_body(chapter)
    assert post_json.call_args[0][0].endswith("api/reader/get")
    assert post_json.call_args[1]["json"]["raw_id"] == 123
    assert "<p>Line 1</p>" in body


def test_novelfire_novel_metadata_and_ordered_paginated_toc():
    crawler = NovelFireCrawler()
    novel = Novel(url="http://novelfire.net/book/test/")
    page = PageSoup.create(
        '<h1 class="novel-title">Title</h1><span itemprop="author">Author</span>'
        '<meta property="og:image" content="//cdn.example.test/cover.jpg">'
        '<section class="summary"><div class="content"><p>Line 1</p><p>Line 2</p>'
        '<span class="expand">Show More</span></div></section>'
        '<div class="categories"><a class="property-item">Action</a></div>'
        '<div class="header-stats"><span class="ongoing">Ongoing</span></div>'
        '<div class="alternative-titles">Alternative Names: Alias; 別名; Title</div>'
    )
    first = PageSoup.create(
        '<ul class="chapter-list"><li><a title="Prologue" href="/book/test/chapter-1">0</a></li></ul>'
        '<ul class="pagination"><li><a href="?page=2">2</a></li></ul>'
    )
    second = PageSoup.create(
        '<ul class="chapter-list">'
        '<li><a href="http://novelfire.net/book/test/chapter-1#dup">Prologue</a></li>'
        '<li><a href="/book/test/chapter-2"><span>Chapter 50</span> Last</a></li></ul>'
        '<a rel="next" href="/book/test/chapters">Next</a>'
    )
    with patch.object(crawler.scraper, "get_soup", side_effect=[page, first, second]) as get_soup:
        crawler.read_novel(novel)

    assert get_soup.call_args_list == [
        call("https://novelfire.net/book/test"),
        call("https://novelfire.net/book/test/chapters"),
        call("https://novelfire.net/book/test/chapters?page=2"),
    ]
    assert (novel.title, novel.author, novel.status) == ("Title", "Author", "Ongoing")
    assert novel.aliases == ["Alias", "別名"]
    assert novel.cover_url == "https://cdn.example.test/cover.jpg"
    assert novel.synopsis == "Line 1\nLine 2"
    assert novel.tags == ["Action"]
    assert [(chapter.id, chapter.title, chapter.url) for chapter in novel.chapters] == [
        (1, "Prologue", "https://novelfire.net/book/test/chapter-1"),
        (2, "Chapter 50 Last", "https://novelfire.net/book/test/chapter-2"),
    ]
    assert novel.chapter_count == 2
    assert novel.latest_chapter == "Chapter 50 Last"


def test_novelfire_search_separates_total_from_latest_and_accepts_sparse_cards():
    crawler = NovelFireCrawler()
    page = PageSoup.create(
        '<ul class="novel-list">'
        '<li class="novel-item"><a href="/book/example"><h4>A &amp; B</h4>'
        '<figure class="novel-cover"><img data-src="http://cdn.example.test/cover.jpg"></figure>'
        '<span><i class="icon-book-open"></i> 1,234 Chapters</span></a>'
        '<a href="/book/example/chapter-1234">Chapter 1,300.5</a></li>'
        '<li class="novel-item"><h4><a href="/book/sparse">Sparse</a></h4></li>'
        "</ul>"
    )
    with patch.object(crawler.scraper, "get_soup", return_value=page) as get_soup:
        main, sparse = list(crawler.search("A & B"))
    get_soup.assert_called_once_with("https://novelfire.net/search?keyword=A+%26+B&type=title")
    assert (main.title, main.chapter_count, main.latest_chapter) == (
        "A & B",
        1234,
        "Chapter 1,300.5",
    )
    assert main.cover_url == "https://cdn.example.test/cover.jpg"
    assert sparse.title == "Sparse"
    assert "chapter_count" not in sparse


def test_novelfire_keeps_toc_when_optional_novel_metadata_is_missing():
    crawler = NovelFireCrawler()
    novel = Novel(url="https://novelfire.net/book/sparse")
    page = PageSoup.create("<h1>Sparse</h1>")
    toc = PageSoup.create(
        '<ul class="chapter-list"><li><a href="/book/sparse/chapter-1">Prologue</a></li></ul>'
    )
    with patch.object(crawler.scraper, "get_soup", side_effect=[page, toc]):
        crawler.read_novel(novel)
    assert novel.title == "Sparse"
    assert [chapter.title for chapter in novel.chapters] == ["Prologue"]


def test_novelfire_keeps_story_below_nested_chapter_heading():
    crawler = NovelFireCrawler()
    page = PageSoup.create(
        '<div class="content">Sidebar</div><div class="chapter-content">'
        '<div class="nf-ads"><p id="pf-123">Sponsored slot</p></div>'
        "<nf-banner><p>Injected widget</p></nf-banner>"
        "<section><h3><span>Chapter 1: The Start</span></h3>"
        "<p>Chapter 1 of the diary was blank.</p><p>End of the story.</p>"
        "<p>Translator: A. Person</p></section></div>"
    )
    chapter = Chapter(id=1, url="http://novelfire.net/book/test/chapter-1")
    with patch.object(crawler.scraper, "get_soup", return_value=page) as get_soup:
        crawler.download_chapter(chapter)
    get_soup.assert_called_once_with("https://novelfire.net/book/test/chapter-1")
    assert "Chapter 1 of the diary was blank." in chapter.body
    assert "End of the story." in chapter.body
    assert "Translator: A. Person" in chapter.body
    assert "The Start" not in chapter.body
    assert "Injected widget" not in chapter.body
    assert "Sponsored slot" not in chapter.body
    assert "Sidebar" not in chapter.body


def test_novelhall_broadens_catalog_selector():
    crawler = NovelHallCrawler()
    page = PageSoup.create(
        '<div class="book-info"><h1>Title</h1><div class="booktag"><span class="blue">Author：Auth</span><a class="red">Tag</a></div></div>'
        '<div class="book-img"><img src="/img.jpg"/></div>'
        '<div class="book-catalog"><ul><li><a href="/ch1">Chapter 1</a></li></ul></div>'
    )
    with patch.object(crawler, "get_soup", return_value=page):
        crawler.read_novel_info()
    assert [ch.title for ch in crawler.chapters] == ["Chapter 1"]


def test_novelarrow_metadata_uses_api_novel_info():
    crawler = NovelArrowCrawler()
    novel = Novel(url="https://novelarrow.com/novel/test-book")
    crawler._novel_info = {
        "novel_name": "API Title",
        "novel_author": "API Author",
        "novel_genres": ["Action", "Fantasy"],
        "novel_desc": "API Summary",
    }
    crawler.parse_title(None, novel)
    crawler.parse_authors(None, novel)
    crawler.parse_tags(None, novel)
    crawler.parse_summary(None, novel)
    assert novel.title == "API Title"
    assert novel.author == "API Author"
    assert novel.tags == ["Action", "Fantasy"]
    assert novel.synopsis == "API Summary"
