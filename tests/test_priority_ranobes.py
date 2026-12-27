import json
from unittest.mock import patch

import pytest

from lncrawl.core import Chapter, Novel, PageSoup
from lncrawl.exceptions import LNException
from sources.en.r.ranobes import RanobeLibCrawler

_NET = "https://ranobes.net"
_TOP = "https://ranobes.top"
_BOOK = f"{_NET}/novels/42-the-story.html"
_TOC = f"{_NET}/chapters/42/"


@pytest.fixture
def crawler():
    source = RanobeLibCrawler(origin=f"{_TOP}/")
    source.initialize()
    try:
        yield source
    finally:
        source.close()


def _toc(*rows, page_count=3):
    payload = {
        "pages_count": page_count,
        "chapters": [{"title": title, "link": href} for title, href in rows],
    }
    return PageSoup.create(
        f"<script>\n window.__DATA__  = {json.dumps(payload)};\ninit();</script>"
    )


def test_native_search_keeps_useful_metadata_without_guessing_a_count(crawler):
    page = PageSoup.create(
        """
        <article class="short-cont">
          <h2 class="title"><a href="//ranobes.net/novels/page%2C1%2C7%2C42-the-story.html?ref=list#comments">
            The Story <span class="subtitle">別名 • Other Name</span>
          </a></h2>
          <img data-src="//ranobes.net/uploads/cover.jpg" src="/loading.png">
          <span class="tag_list" itemprop="creator"><a href="/tags/authors/writer/">Writer</a></span>
          <ul><li>Status in COO: <a>Completed</a></li><li>Chapters (Translated): 1,024</li></ul>
          <a href="/the-story-42/1901.html" title="Afterword">Read chapter</a>
        </article>
        <article class="short-cont"><h2 class="title"><a href="/novels/42-the-story.html">Duplicate</a></h2></article>
        <article class="short-cont">
          <h2 class="title"><a href="/novels/84-next-story.html">Next Story</a></h2>
          <ul><li>Chapters (Translated): 2,100+</li><li>Chapters in the original: 2,300</li></ul>
          <a href="/next-story-84/2006.html">Chapter 100</a>
        </article>
        """
    )
    with patch.object(crawler.scraper, "get_soup", return_value=page) as fetch:
        first, second = list(crawler.search(" The Story + sequel/extra "))

    fetch.assert_called_once_with(f"{_NET}/search/The+Story+%2B+sequel%2Fextra/")
    assert (first.title, first.url, first.info) == ("The Story", _BOOK, "Afterword")
    assert first.metadata == {
        "cover_url": f"{_NET}/uploads/cover.jpg",
        "author": "Writer",
        "alternative_names": ["別名", "Other Name"],
        "status": "Completed",
        "chapters_count": 1024,
        "latest_chapter": "Afterword",
    }
    assert second.metadata["latest_chapter"] == "Chapter 100"
    assert "chapters_count" not in second.metadata


def test_novel_reads_every_toc_page_in_reading_order(crawler):
    novel = Novel(url=f"{_NET}/novels/page,1,7,42-the-story.html#comments")
    book = PageSoup.create(
        """
        <h1 class="title"><em>The Story</em> <span class="subtitle">Other Name • 別名</span></h1>
        <div class="r-fullstory-poster"><div class="poster"><img src="//ranobes.net/uploads/cover.jpg"></div></div>
        <div class="moreless__full"><p>The actual synopsis.</p></div>
        <span itemprop="creator"><a>Writer</a></span>
        <span itemprop="genre"><a>Fantasy</a></span><span itemprop="keywords"><a>Adventure</a></span>
        <ul class="r-fullstory-spec"><li>Status in COO: <a>Ongoing</a></li><li>Translation status: <a>Active</a></li></ul>
        <div class="r-fullstory-chapters-foot"><a href="https://ranobes.net/chapters/42/?ref=book">Go to table of contents</a></div>
        """
    )
    pages = {
        _BOOK: book,
        _TOC: _toc(
            ("Afterword", "http://ranobes.net/the-story-42/117.html#read"),
            ("Volume 2, Chapter 1", "/the-story-42/110.html"),
        ),
        f"{_TOC}page/2/": _toc(("Interlude", "/the-story-42/99.html")),
        f"{_TOC}page/3/": _toc(
            ("Chapter 1", "//ranobes.net/the-story-42/15.html"),
            ("Prologue", "/the-story-42/12.html"),
        ),
    }

    # TaskManager yields completed requests rather than the order they were submitted.
    def newest_page_first(futures, **kwargs):
        return (future.result() for future in sorted(futures, key=lambda f: f.result()[0]))

    with (
        patch.object(crawler.scraper, "get_soup", side_effect=pages.__getitem__),
        patch.object(crawler.taskman, "resolve", side_effect=newest_page_first),
    ):
        crawler.read_novel(novel)

    assert (novel.title, novel.author, novel.status, novel.translation_status) == (
        "The Story",
        "Writer",
        "Ongoing",
        "Active",
    )
    assert novel.alternative_names == ["Other Name", "別名"]
    assert novel.cover_url == f"{_NET}/uploads/cover.jpg"
    assert novel.tags == ["Fantasy", "Adventure"]
    assert "The actual synopsis." in novel.synopsis
    assert novel.chapters_count == 5
    assert novel.latest_chapter == "Afterword"
    assert [(chapter.id, chapter.title, chapter.url) for chapter in novel.chapters] == [
        (1, "Prologue", f"{_NET}/the-story-42/12.html"),
        (2, "Chapter 1", f"{_NET}/the-story-42/15.html"),
        (3, "Interlude", f"{_NET}/the-story-42/99.html"),
        (4, "Volume 2, Chapter 1", f"{_NET}/the-story-42/110.html"),
        (5, "Afterword", f"{_NET}/the-story-42/117.html"),
    ]


@pytest.mark.parametrize("repeated", [False, True])
def test_toc_does_not_publish_a_partial_book(crawler, repeated):
    novel = Novel(url=_BOOK)
    book = PageSoup.create(
        f'<div class="r-fullstory-chapters-foot"><a href="{_TOC}">Contents</a></div>'
    )
    first = _toc(("Chapter 2", "/the-story-42/99.html"), page_count=2)
    second = (
        _toc(("Chapter 2", "/the-story-42/99.html"), page_count=2)
        if repeated
        else PageSoup.create("<h1>Unavailable</h1>")
    )
    pages = {_TOC: first, f"{_TOC}page/2/": second}
    expected = "repeated a chapter" if repeated else "No Ranobes chapter data"

    with patch.object(crawler.scraper, "get_soup", side_effect=pages.__getitem__):
        with pytest.raises(LNException, match=expected):
            crawler.parse_chapter_list(book, novel)
    assert not novel.chapters


def test_reader_preserves_prose_and_illustrations_while_removing_ranobes_ads(crawler):
    chapter = Chapter(id=1, url=f"{_TOP}/the-story-42/12.html")
    page = PageSoup.create(
        """
        <div class="comments"><p>Comment thread</p></div>
        <div id="arrticle">
          <p>She had already put the advertisement away.</p>
          <div id="adfox_893"><p>Sponsored slot</p></div>
          <p class="free-support">Support link</p>
          <p data-ad-slot="321">Injected placement</p>
          <p>[Ad]</p>
          <p><em>The final line.</em></p>
          <img src="/uploads/map.jpg">
        </div>
        """
    )
    with patch.object(crawler.scraper, "get_soup", return_value=page):
        crawler.download_chapter(chapter)

    body = chapter.body
    assert "She had already put the advertisement away." in body
    assert "<em>The final line.</em>" in body
    assert f'src="{_TOP}/uploads/map.jpg"' in body
    for removed in (
        "Comment thread",
        "Sponsored slot",
        "Support link",
        "Injected placement",
        "[Ad]",
    ):
        assert removed not in body


def test_reader_preserves_image_only_paragraphs_and_picks_lazy_urls(crawler):
    chapter = Chapter(id=1, title="Chapter 1", url=f"{_NET}/the-story-42/12.html")
    page = PageSoup.create(
        """
        <div id="arrticle">
          <p>She had already put the advertisement away.</p>
          <p><img src="/map.jpg" class="illust" onclick="alert(1)"></p>
          <p><a href="/art"><img data-src="/art.jpg" src="/placeholder.gif" data-extra="drop"></a></p>
          <img data-src="/bare-art.jpg" src="/placeholder.gif" class="lazy" onerror="bad()">
          <p>   \n\t  <img src="/spaced.jpg">  </p>
          <p>   </p>
          <p><img data-src="   " src="javascript:alert(1)"></p>
          <p><img data-src="data:image/gif;base64,R0lGODlhAQABAAAAACw=" src="/fallback.jpg"></p>
          <div id="adfox_893"><p><img src="/ad-banner.jpg"></p></div>
          <p class="free-support"><img src="/sponsor.jpg"></p>
          <p data-ad-slot="321"><img src="/slot-ad.jpg"></p>
          <p>[Ad]</p>
        </div>
        """
    )
    with patch.object(crawler.scraper, "get_soup", return_value=page):
        crawler.download_chapter(chapter)

    body = chapter.body
    assert "She had already put the advertisement away." in body
    assert f'<p><img src="{_NET}/map.jpg"/></p>' in body
    assert f'<p><img src="{_NET}/art.jpg"/></p>' in body
    assert f'<p><img src="{_NET}/bare-art.jpg"/></p>' in body
    assert f'<p><img src="{_NET}/spaced.jpg"/></p>' in body
    assert f'<p><img src="{_NET}/fallback.jpg"/></p>' in body
    for forbidden in (
        "placeholder.gif",
        "ad-banner.jpg",
        "sponsor.jpg",
        "slot-ad.jpg",
        "[Ad]",
        "javascript:",
        "data:image",
        "onclick",
        "onerror",
        "data-extra",
        "data-src",
        "class=",
    ):
        assert forbidden not in body


@pytest.mark.parametrize(
    "lazy", ["#", "#placeholder", "https://[broken/map.jpg", "https:///map.jpg", "//:80/map.jpg"]
)
def test_invalid_lazy_images_fall_back_before_url_resolution(crawler, lazy):
    chapter = Chapter(id=1, url=f"{_NET}/the-story-42/12.html")
    page = PageSoup.create(
        f'<div id="arrticle"><p><img data-src="{lazy}" src="/map.jpg"></p></div>'
        '<div class="r-fullstory-poster"><div class="poster">'
        f'<img data-lazy-src="{lazy}" src="//cdn.example.org/cover.jpg"></div></div>'
    )
    novel = Novel(url=_BOOK)
    crawler.parse_cover(page, novel)
    with patch.object(crawler.scraper, "get_soup", return_value=page):
        crawler.download_chapter(chapter)

    assert novel.cover_url == "https://cdn.example.org/cover.jpg"
    assert chapter.body == f'<p><img src="{_NET}/map.jpg"/></p>'


def test_cleaner_allows_source_specific_image_attribute_override(crawler):
    crawler.cleaner.image_src_attributes = ["data-hd-src", "data-src", "src"]
    soup = PageSoup.create(
        '<div><p><img data-hd-src="/hd.jpg" data-src="/med.jpg" src="/low.jpg"></p></div>'
    )
    body = crawler.cleaner.extract_contents(soup.select_one("div"))
    assert body == '<p><img src="/hd.jpg"/></p>'

    # Legacy set overrides still prefer lazy attributes over src deterministically.
    crawler.cleaner.image_src_attributes = {"data-original", "src"}
    soup2 = PageSoup.create(
        '<div><p><img data-original="/orig.jpg" src="/placeholder.gif"></p></div>'
    )
    body2 = crawler.cleaner.extract_contents(soup2.select_one("div"))
    assert body2 == '<p><img src="/orig.jpg"/></p>'


def test_lazy_image_ids_links_and_epub_entries_are_stable_across_hash_seeds(tmp_path):
    import json
    import os
    from pathlib import Path
    import subprocess
    import sys

    repo_root = Path(__file__).resolve().parents[1]
    driver = """
import io, json, sys, zipfile
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from PIL import Image

from lncrawl.context import ctx
from lncrawl.core import Chapter as CoreChapter, PageSoup
from lncrawl.dao import Chapter, ChapterImage, Novel, Volume
from lncrawl.services.binder.epub import make_epub
from sources.en.r.ranobes import RanobeLibCrawler

out_dir = Path(sys.argv[1])
crawler = RanobeLibCrawler(origin="https://ranobes.net/")
crawler.initialize()
try:
    ch = CoreChapter(id=1, title="Chapter 1", url="https://ranobes.net/the-story-42/12.html")
    page = PageSoup.create(
        '<div id="arrticle">'
        '<p><img src="/map.jpg"></p>'
        '<p><a href="/art"><img data-src="/art.jpg" src="/placeholder.gif"></a></p>'
        '<img data-src="/bare.jpg" src="/placeholder.gif">'
        '<p>[Ad]</p>'
        '</div>'
    )
    with patch.object(crawler.scraper, "get_soup", return_value=page):
        crawler.download_chapter(ch)
    crawler.format_chapter(ch)

    novel = Novel(id="n1", domain="ranobes.net", url="https://ranobes.net/novels/42-s.html", title="Story")
    vol = Volume(id="v1", novel_id="n1", serial=1, title="Volume 1")
    db_ch = Chapter(id="c1", novel_id="n1", volume_id="v1", serial=1, url=ch.url, title=ch.title, is_done=True)

    # Save chapter body and synthetic JPEG images for EPUB binding
    root = out_dir / "files"
    (root / db_ch.content_file).parent.mkdir(parents=True, exist_ok=True)
    (root / db_ch.content_file).write_text(ch.body, encoding="utf-8")

    img_buf = io.BytesIO()
    Image.new("RGB", (4, 4), color=(10, 20, 30)).save(img_buf, format="JPEG")
    jpeg_bytes = img_buf.getvalue()

    db_images = []
    for img_id, img_url in sorted(ch.images.items()):
        img_row = ChapterImage(id=img_id, novel_id="n1", chapter_id="c1", url=img_url, is_done=True)
        img_path = root / img_row.image_file
        img_path.parent.mkdir(parents=True, exist_ok=True)
        img_path.write_bytes(jpeg_bytes)
        db_images.append(img_row)

    from lncrawl.dao import Artifact

    work_dir = out_dir / "work"
    work_dir.mkdir(parents=True, exist_ok=True)
    artifact = Artifact(novel_id=novel.id, file_name="book.epub", format="epub")
    epub_out = root / artifact.output_file
    with (
        patch.object(ctx, "files", SimpleNamespace(
            resolve=lambda p: root / p,
            exists=lambda p: (root / p).is_file(),
            load=lambda p: (root / p).read_bytes(),
            load_text=lambda p: (root / p).read_text(encoding="utf-8"),
        )),
        patch.object(ctx, "novels", SimpleNamespace(get=lambda *a, **k: novel)),
        patch.object(ctx, "volumes", SimpleNamespace(list=lambda *a, **k: [vol])),
        patch.object(ctx, "chapters", SimpleNamespace(list=lambda *a, **k: [db_ch])),
        patch.object(ctx, "images", SimpleNamespace(list=lambda *a, **k: db_images)),
    ):
        make_epub(work_dir, artifact)

    with zipfile.ZipFile(epub_out, "r") as zf:
        entries = sorted(zf.namelist())
        chap_xhtml = zf.read("EPUB/chapter_00001.xhtml").decode("utf-8")

    print(json.dumps({
        "body": ch.body,
        "images": ch.images,
        "entries": entries,
        "chap_xhtml": chap_xhtml,
    }, sort_keys=True))
finally:
    crawler.close()
"""
    script = tmp_path / "hashseed_check.py"
    script.write_text(driver, encoding="utf-8")

    results = []
    for seed in ("1", "42", "1337", "999999"):
        seed_dir = tmp_path / f"seed_{seed}"
        seed_dir.mkdir()
        env = os.environ.copy()
        env["PYTHONPATH"] = str(repo_root)
        env["PYTHONHASHSEED"] = seed
        env["LNCRAWL_DATA_PATH"] = str(seed_dir / "app")
        env["PYTHON_DOTENV_DISABLED"] = "1"
        env.pop("LNCRAWL_CONFIG", None)
        env.pop("DATABASE_URL", None)
        proc = subprocess.run(
            [sys.executable, str(script), str(seed_dir)],
            env=env,
            capture_output=True,
            text=True,
            timeout=30,
        )
        assert proc.returncode == 0, f"seed={seed}: {proc.stderr}"
        results.append(json.loads(proc.stdout))

    first = results[0]
    assert set(first["images"].values()) == {
        f"{_NET}/map.jpg",
        f"{_NET}/art.jpg",
        f"{_NET}/bare.jpg",
    }
    for img_id in first["images"]:
        assert f"EPUB/images/{img_id}.jpg" in first["entries"]
        assert f'src="images/{img_id}.jpg"' in first["chap_xhtml"]
    assert "placeholder" not in first["body"]
    for other in results[1:]:
        assert other == first


def test_ranobes_bounded_toc_caps_inflight_when_oldest_page_is_delayed(crawler):
    from threading import Event, Lock, Thread
    import time

    crawler.taskman.init_executor(2)  # window = 4
    total_pages = 15
    novel = Novel(url=_BOOK)
    book = PageSoup.create(
        f'<div class="r-fullstory-chapters-foot"><a href="{_TOC}">Contents</a></div>'
    )

    oldest_started = Event()
    release_oldest = Event()
    lock = Lock()
    requested_pages = []
    completed_out_of_order = []

    def fake_get_soup(url):
        p = int(url.rstrip("/").split("/")[-1]) if "/page/" in url else 1
        with lock:
            requested_pages.append(p)
        if p == total_pages:
            oldest_started.set()
            assert release_oldest.wait(timeout=5)
        elif p in (total_pages - 1, total_pages - 2):
            with lock:
                completed_out_of_order.append(p)
        base = (total_pages - p) * 2
        return _toc(
            (f"Chapter {base + 2}", f"/the-story-42/{base + 2}.html"),
            (f"Chapter {base + 1}", f"/the-story-42/{base + 1}.html"),
            page_count=total_pages,
        )

    def releaser():
        assert oldest_started.wait(timeout=5)
        deadline = time.monotonic() + 5
        while time.monotonic() < deadline:
            with lock:
                if (total_pages - 1) in completed_out_of_order:
                    break
            time.sleep(0.01)
        # Page 1 (initial) + at most 4 pages in window (15, 14, 13, 12) = at most 5 requests so far.
        with lock:
            assert len(requested_pages) <= 5, f"exceeded window: {requested_pages}"
        release_oldest.set()

    t = Thread(target=releaser, daemon=True)
    t.start()
    try:
        with patch.object(crawler.scraper, "get_soup", side_effect=fake_get_soup):
            crawler.parse_chapter_list(book, novel)
        t.join(timeout=5)
        assert requested_pages.count(1) == 1
        assert len(requested_pages) == total_pages
        assert [(c.id, c.title) for c in novel.chapters] == [
            (i, f"Chapter {i}") for i in range(1, total_pages * 2 + 1)
        ]
    finally:
        release_oldest.set()


@pytest.mark.parametrize("mode", ["drift", "malformed", "duplicate", "duplicate_first", "cancel"])
def test_ranobes_bounded_toc_stops_on_drift_malformed_duplicate_or_cancel(crawler, mode):
    from lncrawl.exceptions import AbortedException

    crawler.taskman.init_executor(1)  # window = 2
    total_pages = 15
    novel = Novel(url=_BOOK)
    book = PageSoup.create(
        f'<div class="r-fullstory-chapters-foot"><a href="{_TOC}">Contents</a></div>'
    )
    requested = []

    def fake_get_soup(url):
        p = int(url.rstrip("/").split("/")[-1]) if "/page/" in url else 1
        requested.append(p)
        if p == 1:
            return _toc(("Chapter 30", "/the-story-42/30.html"), page_count=total_pages)
        if mode == "drift" and p == total_pages:
            return _toc(("Chapter 1", "/the-story-42/1.html"), page_count=total_pages + 1)
        if mode == "malformed" and p == total_pages:
            return PageSoup.create("<script>window.__DATA__ = {bad json;</script>")
        if mode == "duplicate_first" and p == total_pages:
            return _toc(("Chapter 1", "/the-story-42/30.html"), page_count=total_pages)
        if mode == "duplicate" and p == total_pages - 1:
            return _toc(("Chapter 1", "/the-story-42/1.html"), page_count=total_pages)
        if mode == "cancel" and p == total_pages:
            crawler.taskman.signal.set()
        base = (total_pages - p) * 2 + 1
        return _toc((f"Chapter {base}", f"/the-story-42/{base}.html"), page_count=total_pages)

    with patch.object(crawler.scraper, "get_soup", side_effect=fake_get_soup):
        if mode == "cancel":
            with pytest.raises(AbortedException):
                crawler.parse_chapter_list(book, novel)
        else:
            with pytest.raises(LNException):
                crawler.parse_chapter_list(book, novel)
    assert not novel.chapters
    assert len(requested) <= 5
