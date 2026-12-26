from threading import Event
from types import SimpleNamespace
from unittest.mock import patch
import xml.etree.ElementTree as ET
import zipfile

import pytest
from scraper.exceptions import Blocked, Layer
from sqlmodel import Session, SQLModel, create_engine

from lncrawl.commands.crawl.crawl import parse_chapter_ranges, select_chapter_ids
from lncrawl.context import ctx
from lncrawl.core import Novel as CoreNovel, PageSoup
from lncrawl.dao import Artifact, Chapter, ChapterImage, Novel, Volume
from lncrawl.exceptions import LNException
from lncrawl.services.binder.epub import make_epub
from sources.en.f.fanmtl import FanMTLCrawler
from sources.en.n.novelpub import NovelpubCrawler


def _novelpub_page(items, *, page_count=3):
    lis = "".join(f'<li><a href="{href}" title="{title}">{title}</a></li>' for title, href in items)
    links = "".join(
        f'<li><a href="/novel/story/chapters/page-{p}">{p}</a></li>'
        for p in range(1, page_count + 1)
    )
    return PageSoup.create(
        f'<ul class="chapter-list">{lis}</ul>'
        f'<div class="pagination-container"><ul>{links}</ul></div>'
    )


def _fanmtl_page(items, *, pagination_html=""):
    lis = "".join(f'<li><a href="{href}" title="{title}">{title}</a></li>' for title, href in items)
    return PageSoup.create(
        f'<div id="chapters"><ul class="chapter-list">{lis}</ul>'
        f'<div class="pagination">{pagination_html}</div></div>'
    )


def _bind_and_check_spine(monkeypatch, tmp_path, core_novel: CoreNovel):
    engine = create_engine("sqlite://")
    tables = [model.__table__ for model in (Novel, Volume, Chapter, ChapterImage)]
    SQLModel.metadata.create_all(engine, tables=tables)
    root = tmp_path / "files"

    monkeypatch.setattr(
        ctx, "db", SimpleNamespace(session=lambda: Session(engine, expire_on_commit=False))
    )
    monkeypatch.setattr(
        ctx,
        "files",
        SimpleNamespace(
            resolve=lambda p: root / p,
            exists=lambda p: (root / p).is_file(),
            load=lambda p: (root / p).read_bytes(),
            load_text=lambda p: (root / p).read_text(encoding="utf-8"),
        ),
    )
    try:
        novel = Novel(
            id="n1",
            domain="example.com",
            url=core_novel.url,
            title=core_novel.title or "Story",
            chapter_count=len(core_novel.chapters),
            volume_count=len(core_novel.volumes),
        )
        with ctx.db.session() as sess:
            sess.add(novel)
            sess.commit()
        ctx.volumes.sync(novel.id, core_novel.volumes)
        ctx.chapters.sync(novel.id, core_novel.chapters)

        # Range 2-2 must select Chapter B; last 1 must select Chapter C
        range2_ids = select_chapter_ids(novel, parse_chapter_ranges("2-2"))
        assert len(range2_ids) == 1
        assert ctx.chapters.get(range2_ids[0]).title == "Chapter B"

        last1_ids = ctx.chapters.list_ids(novel_id=novel.id, descending=True, limit=1)
        assert ctx.chapters.get(last1_ids[0]).title == "Chapter C"

        # Write synthetic bodies and bind EPUB to check full spine order A / B / C
        all_ids = ctx.chapters.list_ids(novel_id=novel.id)
        for cid in all_ids:
            ch = ctx.chapters.get(cid)
            p = root / ch.content_file
            p.parent.mkdir(parents=True, exist_ok=True)
            p.write_text(f"<p>Body of {ch.title}</p>", encoding="utf-8")

        work_dir = tmp_path / "work"
        work_dir.mkdir(parents=True, exist_ok=True)
        artifact = Artifact(novel_id=novel.id, file_name="book.epub", format="epub")
        make_epub(work_dir, artifact)

        with zipfile.ZipFile(root / artifact.output_file, "r") as zf:
            opf = ET.fromstring(zf.read("EPUB/content.opf"))
            ns = {"opf": "http://www.idpf.org/2007/opf"}
            id_to_href = {
                item.attrib["id"]: item.attrib["href"]
                for item in opf.findall(".//opf:manifest/opf:item", ns)
            }
            chapter_hrefs = [
                id_to_href[ref.attrib["idref"]]
                for ref in opf.findall(".//opf:spine/opf:itemref", ns)
                if id_to_href.get(ref.attrib["idref"], "").startswith("chapter_")
            ]
            bodies = [zf.read(f"EPUB/{href}").decode("utf-8") for href in chapter_hrefs]

        assert len(bodies) == 3
        assert "Body of Chapter A" in bodies[0]
        assert "Body of Chapter B" in bodies[1]
        assert "Body of Chapter C" in bodies[2]
    finally:
        engine.dispose()


def test_novelpub_preserves_order_when_page3_resolves_before_page2(monkeypatch, tmp_path):
    crawler = NovelpubCrawler()
    crawler.taskman.init_executor(2)
    novel = CoreNovel(url="https://www.novelpub.com/novel/story", title="Story")
    page3_done = Event()

    pages = {
        "https://www.novelpub.com/novel/story/chapters": _novelpub_page(
            [("Chapter A", "/novel/story/chapter-1")]
        ),
        "https://www.novelpub.com/novel/story/chapters/page-2": _novelpub_page(
            [("Chapter B", "/novel/story/chapter-2")]
        ),
        "https://www.novelpub.com/novel/story/chapters/page-3": _novelpub_page(
            [("Chapter C", "/novel/story/chapter-3")]
        ),
    }

    def fake_get_soup(url):
        if url.endswith("/page-2"):
            assert page3_done.wait(timeout=5)
            return pages[url]
        result = pages[url]
        if url.endswith("/page-3"):
            page3_done.set()
        return result

    try:
        with patch.object(crawler.scraper, "get_soup", side_effect=fake_get_soup):
            crawler.parse_chapter_list(PageSoup.create("<div></div>"), novel)
        crawler.format_novel(novel)

        assert [(c.id, c.title, c.url) for c in novel.chapters] == [
            (1, "Chapter A", "https://www.novelpub.com/novel/story/chapter-1"),
            (2, "Chapter B", "https://www.novelpub.com/novel/story/chapter-2"),
            (3, "Chapter C", "https://www.novelpub.com/novel/story/chapter-3"),
        ]
        _bind_and_check_spine(monkeypatch, tmp_path, novel)
    finally:
        page3_done.set()
        crawler.close()


@pytest.mark.parametrize("failure_mode", ["blocked", "none", "empty", "repeat_page1"])
def test_novelpub_rejects_missing_empty_or_repeated_page2(failure_mode):
    crawler = NovelpubCrawler()
    crawler.taskman.init_executor(2)
    novel = CoreNovel(url="https://www.novelpub.com/novel/story", title="Story")

    page1 = _novelpub_page([("Chapter A", "/novel/story/chapter-1")])
    page3 = _novelpub_page([("Chapter C", "/novel/story/chapter-3")])

    def fake_get_soup(url):
        if url.endswith("/chapters"):
            return page1
        if url.endswith("/page-2"):
            if failure_mode == "blocked":
                raise Blocked(Layer.ACCESS, "blocked on page 2")
            if failure_mode == "none":
                return None
            if failure_mode == "empty":
                return _novelpub_page([])
            if failure_mode == "repeat_page1":
                return _novelpub_page([("Chapter A", "/novel/story/chapter-1")])
        return page3

    try:
        with patch.object(crawler.scraper, "get_soup", side_effect=fake_get_soup):
            if failure_mode == "blocked":
                with pytest.raises(Blocked):
                    crawler.parse_chapter_list(PageSoup.create("<div></div>"), novel)
            else:
                with pytest.raises(LNException):
                    crawler.parse_chapter_list(PageSoup.create("<div></div>"), novel)
        assert not novel.chapters
    finally:
        crawler.close()


@pytest.mark.parametrize(
    "layout",
    ["explicit_1based", "omitted_page1", "ambiguous_last_only_overlap", "zero_based"],
)
def test_fanmtl_preserves_order_and_handles_landing_overlap(monkeypatch, tmp_path, layout):
    crawler = FanMTLCrawler()
    crawler.taskman.init_executor(2)
    novel = CoreNovel(url="https://www.fanmtl.com/novel/story.html", title="Story")
    last_done = Event()
    requested = []

    if layout == "explicit_1based":
        pagination = (
            '<a href="/listchapters?page=1">1</a>'
            '<a href="/listchapters?page=2">2</a>'
            '<a href="/listchapters?page=3">3</a>'
        )
        delay_url_suffix, fast_url_suffix = "page=2", "page=3"
        page_map = {
            "page=2": _fanmtl_page([("Chapter B", "/novel/story_2.html")]),
            "page=3": _fanmtl_page([("Chapter C", "/novel/story_3.html")]),
        }
    elif layout == "omitted_page1":
        pagination = '<a href="/listchapters?page=2">2</a><a href="/listchapters?page=3">3</a>'
        delay_url_suffix, fast_url_suffix = "page=2", "page=3"
        page_map = {
            "page=2": _fanmtl_page([("Chapter B", "/novel/story_2.html")]),
            "page=3": _fanmtl_page([("Chapter C", "/novel/story_3.html")]),
        }
    elif layout == "ambiguous_last_only_overlap":
        pagination = '<a href="/listchapters?page=3">Last</a>'
        delay_url_suffix, fast_url_suffix = "page=2", "page=3"
        page_map = {
            "page=1": _fanmtl_page([("Chapter A", "/novel/story_1.html")]),
            "page=2": _fanmtl_page([("Chapter B", "/novel/story_2.html")]),
            "page=3": _fanmtl_page([("Chapter C", "/novel/story_3.html")]),
        }
    else:  # zero_based
        pagination = '<a href="/listchapters?page=1">2</a><a href="/listchapters?page=2">3</a>'
        delay_url_suffix, fast_url_suffix = "page=1", "page=2"
        page_map = {
            "page=1": _fanmtl_page([("Chapter B", "/novel/story_2.html")]),
            "page=2": _fanmtl_page([("Chapter C", "/novel/story_3.html")]),
        }

    landing = _fanmtl_page([("Chapter A", "/novel/story_1.html")], pagination_html=pagination)

    def fake_get_soup(url):
        requested.append(url)
        key = url.split("?")[-1]
        if key == delay_url_suffix:
            assert last_done.wait(timeout=5)
            return page_map[key]
        res = page_map[key]
        if key == fast_url_suffix:
            last_done.set()
        return res

    try:
        with patch.object(crawler.scraper, "get_soup", side_effect=fake_get_soup):
            crawler.parse_chapter_list(landing, novel)
        crawler.format_novel(novel)

        assert [(c.id, c.title, c.url) for c in novel.chapters] == [
            (1, "Chapter A", "https://www.fanmtl.com/novel/story_1.html"),
            (2, "Chapter B", "https://www.fanmtl.com/novel/story_2.html"),
            (3, "Chapter C", "https://www.fanmtl.com/novel/story_3.html"),
        ]
        if layout in ("explicit_1based", "omitted_page1"):
            assert all("page=1" not in u for u in requested)
        _bind_and_check_spine(monkeypatch, tmp_path, novel)
    finally:
        last_done.set()
        crawler.close()


@pytest.mark.parametrize("query", ["page=bad", "page", "page=", "page=-1", "page=1&page=bad"])
def test_fanmtl_rejects_malformed_pagination_without_publishing_landing(query):
    crawler = FanMTLCrawler()
    novel = CoreNovel(url="https://example.com/novel/story.html")
    landing = _fanmtl_page(
        [("Chapter A", "/novel/story_1.html")],
        pagination_html=f'<a href="?{query}">Next</a>',
    )
    try:
        with pytest.raises(LNException, match="Invalid chapter list page number"):
            crawler.parse_chapter_list(landing, novel)
        assert not novel.chapters
    finally:
        crawler.close()


def test_fanmtl_ignores_navigation_without_a_page_parameter():
    crawler = FanMTLCrawler()
    novel = CoreNovel(url="https://example.com/novel/story.html")
    landing = _fanmtl_page(
        [("Chapter A", "/novel/story_1.html")],
        pagination_html='<a href="#chapters">1</a><a href="?sort=asc">Oldest</a>',
    )
    try:
        crawler.parse_chapter_list(landing, novel)
        assert [chapter.title for chapter in novel.chapters] == ["Chapter A"]
    finally:
        crawler.close()


@pytest.mark.parametrize("failure_mode", ["blocked", "none", "empty", "repeat_page1"])
def test_fanmtl_rejects_missing_empty_or_repeated_page2(failure_mode):
    crawler = FanMTLCrawler()
    crawler.taskman.init_executor(2)
    novel = CoreNovel(url="https://www.fanmtl.com/novel/story.html", title="Story")
    landing = _fanmtl_page(
        [("Chapter A", "/novel/story_1.html")],
        pagination_html=(
            '<a href="/listchapters?page=1">1</a>'
            '<a href="/listchapters?page=2">2</a>'
            '<a href="/listchapters?page=3">3</a>'
        ),
    )

    def fake_get_soup(url):
        if "page=2" in url:
            if failure_mode == "blocked":
                raise Blocked(Layer.ACCESS, "blocked on page 2")
            if failure_mode == "none":
                return None
            if failure_mode == "empty":
                return _fanmtl_page([])
            if failure_mode == "repeat_page1":
                return _fanmtl_page([("Chapter A", "/novel/story_1.html")])
        return _fanmtl_page([("Chapter C", "/novel/story_3.html")])

    try:
        with patch.object(crawler.scraper, "get_soup", side_effect=fake_get_soup):
            if failure_mode == "blocked":
                with pytest.raises(Blocked):
                    crawler.parse_chapter_list(landing, novel)
            else:
                with pytest.raises(LNException):
                    crawler.parse_chapter_list(landing, novel)
        assert not novel.chapters
    finally:
        crawler.close()
