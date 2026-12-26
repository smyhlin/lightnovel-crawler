import os
from pathlib import Path
import shutil
import subprocess
import sys
from unittest.mock import patch
import zipfile

from sqlalchemy import event
from sqlmodel import Session, SQLModel, create_engine

from lncrawl.context import ctx
from lncrawl.core import Chapter as CoreChapter
from lncrawl.dao import Artifact, Chapter, ChapterImage, Novel, OutputFormat, Volume
from lncrawl.services.binder.epub import make_epub
from lncrawl.services.file import FileService
from sources.en.r.ranobes import RanobeLibCrawler


class _TempFiles(FileService):
    def __init__(self, root: Path) -> None:
        self._root = root

    @property
    def root(self) -> Path:
        return self._root


def test_plain_prose_and_escaped_markup_skip_image_dom_parse_and_preserve_prefilled_map():
    crawler = RanobeLibCrawler()
    parse_calls = 0
    orig_make_soup = crawler.scraper.make_soup

    def counting_soup(*args, **kwargs):
        nonlocal parse_calls
        parse_calls += 1
        return orig_make_soup(*args, **kwargs)

    try:
        with patch.object(crawler.scraper, "make_soup", side_effect=counting_soup):
            # 1) Plain prose: zero DOM parses, body not rewritten
            plain_body = "<p>She studied the imagery carefully.</p><p>No pictures here.</p>"
            ch_plain = CoreChapter(
                id=1, title="Ch 1", url="https://ranobes.net/c/1", body=plain_body
            )
            crawler.format_chapter(ch_plain)
            assert ch_plain.success
            assert ch_plain.body == plain_body
            assert ch_plain.images == {}
            assert parse_calls == 0

            # 2) Escaped markup: zero DOM parses, escaped text preserved intact
            escaped_body = '<p>Literal &lt;img src="https://ranobes.net/fake.jpg"&gt; text.</p>'
            ch_esc = CoreChapter(
                id=2, title="Ch 2", url="https://ranobes.net/c/2", body=escaped_body
            )
            crawler.format_chapter(ch_esc)
            assert ch_esc.success
            assert ch_esc.body == escaped_body
            assert ch_esc.images == {}
            assert parse_calls == 0

            # 3) Pre-filled image map on plain prose: preserved untouched, zero DOM parses
            ch_prefilled = CoreChapter(
                id=3,
                title="Ch 3",
                url="https://ranobes.net/c/3",
                body="<p>Pre-filled chapter</p>",
                images={"pre123": "https://ranobes.net/pre.jpg"},
            )
            crawler.format_chapter(ch_prefilled)
            assert ch_prefilled.success
            assert ch_prefilled.images == {"pre123": "https://ranobes.net/pre.jpg"}
            assert parse_calls == 0

            # 4) Upper-case IMG tag: falls back to DOM parser and extracts image
            ch_upper = CoreChapter(
                id=4,
                title="Ch 4",
                url="https://ranobes.net/c/4",
                body='<p>Before</p><p><IMG SRC="/upper.jpg"></p>',
            )
            crawler.format_chapter(ch_upper)
            assert ch_upper.success
            assert parse_calls == 1
            assert list(ch_upper.images.values()) == ["https://ranobes.net/upper.jpg"]
            img_id = next(iter(ch_upper.images))
            assert f'src="images/{img_id}.jpg"' in ch_upper.body
    finally:
        crawler.close()


def test_disposable_spool_skips_empty_image_selects_but_desktop_and_refresh_reconcile(
    monkeypatch, tmp_path
):
    files = _TempFiles(tmp_path / "files")
    work = tmp_path / "work"
    work.mkdir()
    engine = create_engine("sqlite://")
    tables = [m.__table__ for m in (Novel, Volume, Chapter, ChapterImage)]
    SQLModel.metadata.create_all(engine, tables=tables)

    image_selects: list[str] = []

    @event.listens_for(engine, "before_cursor_execute")
    def on_sql(_conn, _cursor, stmt, _params, _ctx, _execmany):
        if stmt.lstrip().startswith("SELECT") and "FROM chapter_images" in stmt:
            image_selects.append(stmt)

    class _DisposableDB:
        is_disposable_spool = True

        def session(self):
            return Session(engine, expire_on_commit=False)

    class _PersistentDB:
        is_disposable_spool = False

        def session(self):
            return Session(engine, expire_on_commit=False)

    novel = Novel(id="n1", domain="ranobes.net", url="https://ranobes.net/n/1", title="Story")
    vol = Volume(id="v1", novel_id="n1", serial=1, title="Volume 1")
    ch_plain = Chapter(
        id="c1",
        novel_id="n1",
        volume_id="v1",
        serial=1,
        url="https://ranobes.net/n/1/1",
        title="Ch 1",
    )
    ch_mixed = Chapter(
        id="c2",
        novel_id="n1",
        volume_id="v1",
        serial=2,
        url="https://ranobes.net/n/1/2",
        title="Ch 2",
    )
    ch_missing_img = Chapter(
        id="c3",
        novel_id="n1",
        volume_id="v1",
        serial=3,
        url="https://ranobes.net/n/1/3",
        title="Ch 3",
    )

    bodies = {
        "https://ranobes.net/n/1/1": "<p>Plain text chapter.</p>",
        "https://ranobes.net/n/1/2": '<p>Mixed prose.</p><p><img src="/art.jpg"></p>',
        "https://ranobes.net/n/1/3": '<p>Missing image chapter.</p><p><img src="/missing.jpg"></p>',
    }
    crawler = RanobeLibCrawler()
    crawler.download_chapter = lambda ch: setattr(ch, "body", bodies[ch.url])  # type: ignore

    try:
        monkeypatch.setattr(ctx, "files", files)
        with Session(engine, expire_on_commit=False) as sess:
            sess.add_all([novel, vol, ch_plain, ch_mixed, ch_missing_img])
            sess.commit()

        # 1) New plain-prose chapter in disposable spool: 0 image-table SELECTs!
        monkeypatch.setattr(ctx, "db", _DisposableDB())
        with patch("lncrawl.services.crawler.is_workspace", True):
            image_selects.clear()
            saved1 = ctx.crawler.fetch_chapter(None, "c1", custom=crawler, novel=novel)
            assert saved1.is_done
            assert image_selects == []

            # Mixed prose + illustration still syncs image row
            saved2 = ctx.crawler.fetch_chapter(None, "c2", custom=crawler, novel=novel)
            assert saved2.is_done
            saved3 = ctx.crawler.fetch_chapter(None, "c3", custom=crawler, novel=novel)
            assert saved3.is_done

        imgs_c2 = ctx.images.list(chapter_id="c2")
        imgs_c3 = ctx.images.list(chapter_id="c3")
        assert len(imgs_c2) == 1
        assert len(imgs_c3) == 1

        # Save c2 image file, deliberately leave c3 image file missing, and bind EPUB
        img_file_c2 = files.resolve(imgs_c2[0].image_file)
        img_file_c2.parent.mkdir(parents=True, exist_ok=True)
        img_file_c2.write_bytes(b"\xff\xd8\xff\xe0jpegdata")

        art = Artifact(novel_id="n1", file_name="out.epub", format=OutputFormat.epub)
        make_epub(work, art, chapter_ids=("c1", "c2", "c3"), strict=True)
        with zipfile.ZipFile(files.resolve(art.output_file), "r") as zf:
            names = set(zf.namelist())
            assert f"EPUB/images/{imgs_c2[0].id}.jpg" in names
            assert f"EPUB/images/{imgs_c3[0].id}.jpg" not in names
            assert "Plain text chapter." in zf.read("EPUB/chapter_00001.xhtml").decode("utf-8")
            assert f"images/{imgs_c2[0].id}.jpg" in zf.read("EPUB/chapter_00002.xhtml").decode(
                "utf-8"
            )

        # 2) Desktop/refresh illustrated -> plain MUST reconcile and delete old image row & file!
        bodies["https://ranobes.net/n/1/2"] = "<p>Now plain prose only.</p>"
        monkeypatch.setattr(ctx, "db", _PersistentDB())
        with patch("lncrawl.services.crawler.is_workspace", False):
            image_selects.clear()
            refreshed = ctx.crawler.fetch_chapter(
                None, "c2", custom=crawler, refresh=True, novel=novel
            )
            assert refreshed.is_done
            assert len(image_selects) == 1
            assert ctx.images.list(chapter_id="c2") == []
            assert not img_file_c2.exists()
    finally:
        crawler.close()
        engine.dispose()


def test_packaged_workspace_db_marks_disposable_spool_and_skips_empty_image_selects(tmp_path):
    repo_root = Path(__file__).resolve().parents[1]
    staged = tmp_path / "pkg"
    pkg_dir = staged / "lncrawl"
    shutil.copytree(repo_root / "lncrawl", pkg_dir)
    shutil.copytree(repo_root / "workspace" / "lncrawl", pkg_dir, dirs_exist_ok=True)
    (staged / "sources").symlink_to(repo_root / "sources")

    app_dir = tmp_path / "app"
    driver = """
import json
from sqlalchemy import event

from lncrawl.context import ctx
from lncrawl.dao import Chapter, Novel, Volume
from sources.en.r.ranobes import RanobeLibCrawler

ctx.setup()
assert getattr(ctx.db, "is_disposable_spool", False) is True
image_selects = 0

@event.listens_for(ctx.db.engine, "before_cursor_execute")
def on_sql(_conn, _cursor, stmt, _params, _ctx, _execmany):
    global image_selects
    if "FROM chapter_images" in stmt:
        image_selects += 1

novel = Novel(id="n1", domain="ranobes.net", url="https://ranobes.net/n/1", title="Story")
vol = Volume(id="v1", novel_id="n1", serial=1, title="Volume 1")
ch = Chapter(id="c1", novel_id="n1", volume_id="v1", serial=1, url="https://ranobes.net/n/1/1", title="Ch 1")
with ctx.db.session() as sess:
    sess.add_all([novel, vol, ch])
    sess.commit()

crawler = RanobeLibCrawler()
crawler.download_chapter = lambda model: setattr(model, "body", "<p>Pure prose.</p>")
try:
    image_selects = 0
    saved = ctx.crawler.fetch_chapter(None, "c1", custom=crawler, novel=novel)
    assert saved.is_done
    print(json.dumps({"image_selects": image_selects}))
finally:
    crawler.close()
    ctx.destroy()
"""
    script = tmp_path / "run_c5_spool.py"
    script.write_text(driver, encoding="utf-8")
    env = os.environ.copy()
    env["PYTHONPATH"] = str(staged)
    env["LNCRAWL_DATA_PATH"] = str(app_dir)
    proc = subprocess.run(
        [sys.executable, str(script)],
        env=env,
        capture_output=True,
        text=True,
        timeout=30,
    )
    assert proc.returncode == 0, f"stderr={proc.stderr}"
    assert proc.stdout.strip().endswith('{"image_selects": 0}')
