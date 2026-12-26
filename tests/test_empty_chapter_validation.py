import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
from types import SimpleNamespace
from unittest.mock import patch

import pytest
from sqlmodel import Session, SQLModel, create_engine

from lncrawl.context import ctx
from lncrawl.core import Chapter as CoreChapter, PageSoup
from lncrawl.dao import Chapter, ChapterImage, Novel, Volume
from lncrawl.services.crawler import MAX_EMPTY_ATTEMPTS
from sources.en.i.inadequatetrans import InadequateTranslations
from sources.en.l.lemontree import LemonTreeTranslations
from sources.id.indowebnovel import IndowebnovelCrawler


@pytest.mark.parametrize(
    "crawler_cls,empty_html,prose_html",
    [
        (
            IndowebnovelCrawler,
            '<div class="content"><div class="reader"><p>   </p></div></div>',
            '<div class="content"><div class="reader"><p>Hello world</p></div></div>',
        ),
        (
            InadequateTranslations,
            '<div class="entry-content"><p>   </p></div>',
            '<div class="entry-content"><p>Hello world</p></div>',
        ),
        (
            LemonTreeTranslations,
            '<div class="entry-content"><p>&nbsp;</p></div>',
            '<div class="entry-content"><p>Hello world</p></div>',
        ),
    ],
)
def test_legacy_adapters_return_empty_string_when_no_nodes_survive(
    crawler_cls, empty_html, prose_html
):
    crawler = crawler_cls()
    try:
        ch_empty = CoreChapter(id=1, title="Ch 1", url=f"{crawler.home_url}ch-1")
        with patch.object(crawler.scraper, "get_soup", return_value=PageSoup.create(empty_html)):
            crawler.download_chapter(ch_empty)
        assert ch_empty.body == ""
        crawler.format_chapter(ch_empty)
        assert not ch_empty.success

        ch_prose = CoreChapter(id=2, title="Ch 2", url=f"{crawler.home_url}ch-2")
        with patch.object(crawler.scraper, "get_soup", return_value=PageSoup.create(prose_html)):
            crawler.download_chapter(ch_prose)
        crawler.format_chapter(ch_prose)
        assert ch_prose.success
        assert "Hello world" in ch_prose.body
    finally:
        crawler.close()


@pytest.mark.parametrize(
    "markup",
    [
        "",
        "   \n\t  ",
        "<p></p>",
        "<div><p>   </p></div>",
        "<p>&nbsp;</p>",
        "<p>&#160;&#xA0;</p>",
        '<p title="a > b">&#8203;</p>',
        "<p title='a > b'>&nbsp;</p>",
        "<p>\u00a0\u200b</p>",
        "<p><br></p>",
        "<div><br/><br></div>",
        "<!-- comment only -->",
        "<p><img></p>",
        '<p><img src="   "></p>',
    ],
)
def test_format_chapter_rejects_markup_only_bodies_and_reuses_parsed_tree(markup):
    crawler = IndowebnovelCrawler()
    try:
        chapter = CoreChapter(id=1, title="Chapter 1", url="https://indowebnovel.com/ch-1")
        chapter.body = markup
        parse_calls = 0
        orig_make_soup = crawler.scraper.make_soup

        def counting_make_soup(*args, **kwargs):
            nonlocal parse_calls
            parse_calls += 1
            return orig_make_soup(*args, **kwargs)

        with patch.object(crawler.scraper, "make_soup", side_effect=counting_make_soup):
            crawler.format_chapter(chapter)

        assert not chapter.success
        assert chapter.body == ""
        assert parse_calls <= 1
    finally:
        crawler.close()


@pytest.mark.parametrize(
    "markup,ignore_images",
    [
        ("<p>a</p>", False),
        ("<p>!</p>", False),
        ("<p>1</p>", True),
        ('<p title="a > b">!</p>', False),
        ("<p>1 > 0</p>", True),
        ('<img alt="a > b" src="/map.jpg">', True),
        ('<p><img src="https://indowebnovel.com/map.jpg"></p>', False),
        ('<p><img src="https://indowebnovel.com/map.jpg"></p>', True),
    ],
)
def test_format_chapter_preserves_one_char_and_valid_illustrations(markup, ignore_images):
    crawler = IndowebnovelCrawler()
    try:
        chapter = CoreChapter(id=1, title="Chapter 1", url="https://indowebnovel.com/ch-1")
        chapter.body = markup
        parse_calls = 0
        orig_make_soup = crawler.scraper.make_soup

        def counting_make_soup(*args, **kwargs):
            nonlocal parse_calls
            parse_calls += 1
            return orig_make_soup(*args, **kwargs)

        with (
            patch.object(
                type(ctx.config.crawler), "ignore_images", property(lambda _self: ignore_images)
            ),
            patch.object(crawler.scraper, "make_soup", side_effect=counting_make_soup),
        ):
            crawler.format_chapter(chapter)

        assert chapter.success
        assert chapter.body
        assert parse_calls <= 1
    finally:
        crawler.close()


def test_desktop_retry_semantics_for_markup_only_chapter(monkeypatch, tmp_path):
    engine = create_engine("sqlite://")
    tables = [model.__table__ for model in (Novel, Volume, Chapter, ChapterImage)]
    SQLModel.metadata.create_all(engine, tables=tables)
    saved_files = []

    monkeypatch.setattr(ctx, "db", SimpleNamespace(session=lambda: Session(engine)))
    monkeypatch.setattr(
        ctx,
        "files",
        SimpleNamespace(
            resolve=lambda p: tmp_path / p,
            exists=lambda p: (tmp_path / p).is_file(),
            save_text=lambda p, text: saved_files.append((p, text)),
        ),
    )
    monkeypatch.setattr(ctx, "health", SimpleNamespace(record=lambda *a, **k: None))

    url = "https://indowebnovel.com/novel"
    novel = Novel(id="n1", domain="indowebnovel.com", url=url, title="Novel")
    vol = Volume(id="v1", novel_id="n1", serial=1, title="Volume 1")
    ch = Chapter(
        id="c1",
        novel_id="n1",
        volume_id="v1",
        serial=1,
        url=f"{url}/1",
        title="Chapter 1",
    )
    with ctx.db.session() as sess:
        sess.add(novel)
        sess.add(vol)
        sess.add(ch)
        sess.commit()

    crawler = IndowebnovelCrawler()
    blank_page = PageSoup.create(
        '<div class="content"><div class="reader"><p>&nbsp;</p></div></div>'
    )
    try:
        with (
            patch("lncrawl.services.crawler.is_workspace", False),
            patch.object(crawler.scraper, "get_soup", return_value=blank_page),
        ):
            for attempt in range(1, MAX_EMPTY_ATTEMPTS + 1):
                result = ctx.crawler.fetch_chapter(None, "c1", custom=crawler, novel=novel)
                assert result.is_done is (attempt >= MAX_EMPTY_ATTEMPTS)
                assert not saved_files
    finally:
        crawler.close()
        engine.dispose()


def test_packaged_workspace_cli_rejects_mixed_valid_and_blank_indowebnovel_selection(tmp_path):
    repo_root = Path(__file__).resolve().parents[1]
    staged = tmp_path / "pkg"
    pkg_dir = staged / "lncrawl"
    shutil.copytree(repo_root / "lncrawl", pkg_dir)
    shutil.copytree(repo_root / "workspace" / "lncrawl", pkg_dir, dirs_exist_ok=True)
    (staged / "sources").symlink_to(repo_root / "sources")

    app_dir = tmp_path / "app"
    driver = """
import sys
from types import SimpleNamespace
from unittest.mock import patch

import lncrawl
from lncrawl.context import ctx
from lncrawl.core import PageSoup
from sources.id.indowebnovel import IndowebnovelCrawler

novel_url = "https://indowebnovel.com/series/test/"
toc_html = (
    '<div class="series-title">Test Novel</div>'
    '<div class="series-chapter"><ul>'
    '<li><a href="https://indowebnovel.com/series/test/ch-2">Chapter 2</a></li>'
    '<li><a href="https://indowebnovel.com/series/test/ch-1">Chapter 1</a></li>'
    '</ul></div>'
)
pages = {
    novel_url: PageSoup.create(toc_html),
    "https://indowebnovel.com/series/test/ch-1": PageSoup.create(
        '<div class="content"><div class="reader"><p>Valid prose paragraph.</p></div></div>'
    ),
    "https://indowebnovel.com/series/test/ch-2": PageSoup.create(
        '<div class="content"><div class="reader"><p>  </p></div></div>'
    ),
}

crawler = IndowebnovelCrawler()
crawler.scraper.get_soup = lambda url, *a, **k: pages[url]

with (
    patch.object(ctx.sources, "load", lambda *a, **k: None),
    patch.object(ctx.sources, "close", lambda: None),
    patch.object(ctx.sources, "get_domain", lambda u: "indowebnovel.com"),
    patch.object(ctx.sources, "get_source", lambda d: SimpleNamespace(is_disabled=False)),
    patch.object(ctx.sources, "init_crawler", lambda u: crawler),
    patch.object(ctx.scraper, "exit_count", lambda: 1),
):
    sys.argv = ["lncrawl", "crawl", novel_url, "--all", "-f", "epub"]
    lncrawl.main()
"""
    script = tmp_path / "run_c7.py"
    script.write_text(driver, encoding="utf-8")

    r_fd, w_fd = os.pipe()
    env = os.environ.copy()
    env["PYTHONPATH"] = str(staged)
    env["LNCRAWL_DATA_PATH"] = str(app_dir)
    env["WORKSPACE_LN_EVENTS"] = str(w_fd)
    try:
        proc = subprocess.run(
            [sys.executable, str(script)],
            env=env,
            pass_fds=(w_fd,),
            capture_output=True,
            text=True,
            timeout=30,
        )
    finally:
        os.close(w_fd)
        raw_events = os.read(r_fd, 65536).decode("utf-8")
        os.close(r_fd)

    assert proc.returncode == 1, f"rc={proc.returncode}, stdout={proc.stdout}, stderr={proc.stderr}"
    events = [json.loads(line) for line in raw_events.splitlines() if line.strip()]
    error_events = [ev for ev in events if ev.get("type") == "error"]
    output_events = [ev for ev in events if ev.get("type") == "output"]
    assert error_events == [{"type": "error", "code": "chapter_failed"}], f"events={events}"
    assert output_events == []
