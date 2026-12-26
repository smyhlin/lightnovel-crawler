import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
from types import SimpleNamespace
from unittest.mock import patch
import xml.etree.ElementTree as ET
import zipfile

import pytest
from sqlalchemy import event
from sqlmodel import Session, SQLModel, create_engine

from lncrawl.commands.crawl.crawl import parse_chapter_ranges, select_chapter_ids
from lncrawl.context import ctx
from lncrawl.core import Chapter as CoreChapter, Volume as CoreVolume
from lncrawl.dao import Artifact, Chapter, ChapterImage, Novel, OutputFormat, Volume
from lncrawl.exceptions import LNException
from lncrawl.services.binder.epub import make_epub
from lncrawl.services.file import FileService

NS = {
    "x": "http://www.w3.org/1999/xhtml",
    "epub": "http://www.idpf.org/2007/ops",
    "opf": "http://www.idpf.org/2007/opf",
}


class _CountingFiles(FileService):
    def __init__(self, root: Path) -> None:
        self._root = root
        self.exists_paths: list[str] = []

    @property
    def root(self) -> Path:
        return self._root

    def exists(self, path: str) -> bool:
        self.exists_paths.append(path)
        return super().exists(path)


def _extract_epub_structure(epub_path: Path) -> dict:
    with zipfile.ZipFile(epub_path, "r") as zf:
        opf = ET.fromstring(zf.read("EPUB/content.opf"))
        manifest = {
            item.attrib["id"]: item.attrib["href"] for item in opf.findall(".//opf:item", NS)
        }
        spine_hrefs = [
            manifest[ref.attrib["idref"]] for ref in opf.findall(".//opf:spine/opf:itemref", NS)
        ]
        nav = ET.fromstring(zf.read("EPUB/nav.xhtml"))
        toc_links = [
            (a.attrib["href"], a.text) for a in nav.findall(".//x:nav[@epub:type='toc']//x:a", NS)
        ]
        chapters = {
            href: zf.read(f"EPUB/{href}").decode("utf-8")
            for href in spine_hrefs
            if href.startswith("chapter_")
        }
        images = sorted(n for n in zf.namelist() if n.startswith("EPUB/images/"))
        return {
            "spine": spine_hrefs,
            "toc": toc_links,
            "chapters": chapters,
            "images": images,
        }


def test_sparse_epub_binding_scales_with_selected_chapters_and_matches_full_scan(
    monkeypatch, tmp_path
):
    results = {}
    for total_volumes in (20, 60):
        case_dir = tmp_path / f"v{total_volumes}"
        files = _CountingFiles(case_dir / "files")
        work = case_dir / "work"
        work.mkdir(parents=True)
        engine = create_engine("sqlite://")
        tables = [m.__table__ for m in (Novel, Volume, Chapter, ChapterImage)]
        SQLModel.metadata.create_all(engine, tables=tables)

        sql_statements: list[str] = []

        @event.listens_for(engine, "before_cursor_execute")
        def on_sql(_conn, _cursor, stmt, _params, _ctx, _execmany):
            sql_statements.append(stmt)

        try:
            monkeypatch.setattr(
                ctx, "db", SimpleNamespace(session=lambda: Session(engine, expire_on_commit=False))
            )
            monkeypatch.setattr(ctx, "files", files)

            novel = Novel(
                id="n1",
                domain="example.com",
                url="https://example.com/n1",
                title="Sparse Novel",
                chapter_count=2000,
                volume_count=total_volumes,
            )
            with ctx.db.session() as sess:
                sess.add(novel)
                sess.commit()

            vols = [
                CoreVolume(id=v, title=f"Volume {v}", chapters=100 if v <= 20 else 0)
                for v in range(1, total_volumes + 1)
            ]
            chaps = [
                CoreChapter(
                    id=s,
                    volume=1 + (s - 1) // 100,
                    title=f"Chapter {s}",
                    url=f"https://example.com/n1/{s}",
                )
                for s in range(1, 2001)
            ]

            files.exists_paths.clear()
            ctx.volumes.sync(novel.id, vols)
            ctx.chapters.sync(novel.id, chaps)
            # Bulk sync must not dump computed fields / probe chapter files.
            assert files.exists_paths == []

            selected_ids = select_chapter_ids(novel, parse_chapter_ranges("1,999-1001,2000"))
            assert len(selected_ids) == 5

            for cid in selected_ids:
                ch = ctx.chapters.get(cid)
                body = f"<p>Content of chapter {ch.serial}</p>"
                if ch.serial == 1000:
                    body += '<p><img src="images/img1000.jpg" alt="img1000"/></p>'
                    ctx.images.sync(ch, {"img1000": "https://example.com/img1000.jpg"})
                    img = ctx.images.get("img1000")
                    files.save(img.image_file, b"\xff\xd8\xff\xe0fakejpeg")
                    with ctx.db.session() as sess:
                        img.is_done = True
                        sess.merge(img)
                        sess.commit()
                files.save_text(ch.content_file, body)
                with ctx.db.session() as sess:
                    ch.is_done = True
                    sess.merge(ch)
                    sess.commit()

            # 1) Optimized sparse manifest binding
            files.exists_paths.clear()
            sql_statements.clear()
            sparse_art = Artifact(
                novel_id=novel.id, file_name="sparse.epub", format=OutputFormat.epub
            )
            make_epub(work, sparse_art, chapter_ids=selected_ids, strict=True)
            sparse_sql = len(sql_statements)
            sparse_chap_sql = sum(1 for s in sql_statements if "FROM chapters" in s)
            unselected_probes = [
                p
                for p in files.exists_paths
                if "/chapters/" in p
                and not any(f"{s:06}.zst" in p for s in (1, 999, 1000, 1001, 2000))
            ]
            assert unselected_probes == []
            assert sparse_chap_sql == 1

            # 2) Legacy full-scan binding for exact structural parity
            legacy_art = Artifact(
                novel_id=novel.id, file_name="legacy.epub", format=OutputFormat.epub
            )
            make_epub(work, legacy_art)

            sparse_struct = _extract_epub_structure(files.resolve(sparse_art.output_file))
            legacy_struct = _extract_epub_structure(files.resolve(legacy_art.output_file))
            assert sparse_struct == legacy_struct
            assert sparse_struct["images"] == ["EPUB/images/img1000.jpg"]

            results[total_volumes] = (sparse_sql, sparse_chap_sql)
        finally:
            engine.dispose()

    # Adding 40 empty volumes must NOT increase SQL statement count!
    assert results[20] == results[60]


@pytest.mark.parametrize("failure_kind", ["deleted_before_enum", "empty_read_after_enum"])
def test_strict_binder_fails_explicitly_on_missing_or_empty_selected_chapter(
    monkeypatch, tmp_path, failure_kind
):
    files = _CountingFiles(tmp_path / "files")
    work = tmp_path / "work"
    work.mkdir()
    engine = create_engine("sqlite://")
    tables = [m.__table__ for m in (Novel, Volume, Chapter, ChapterImage)]
    SQLModel.metadata.create_all(engine, tables=tables)

    try:
        monkeypatch.setattr(
            ctx, "db", SimpleNamespace(session=lambda: Session(engine, expire_on_commit=False))
        )
        monkeypatch.setattr(ctx, "files", files)

        novel = Novel(
            id="n1",
            domain="example.com",
            url="https://example.com/n1",
            title="Two Chapter Novel",
            chapter_count=2,
            volume_count=1,
        )
        vol = Volume(id="v1", novel_id="n1", serial=1, title="Volume 1")
        ch1 = Chapter(
            id="c1",
            novel_id="n1",
            volume_id="v1",
            serial=1,
            url="https://example.com/1",
            title="Ch 1",
            is_done=True,
        )
        ch2 = Chapter(
            id="c2",
            novel_id="n1",
            volume_id="v1",
            serial=2,
            url="https://example.com/2",
            title="Ch 2",
            is_done=True,
        )
        with ctx.db.session() as sess:
            sess.add_all([novel, vol, ch1, ch2])
            sess.commit()

        files.save_text(ch1.content_file, "<p>First chapter valid text</p>")
        files.save_text(ch2.content_file, "<p>Second chapter valid text</p>")

        if failure_kind == "deleted_before_enum":
            files.resolve(ch2.content_file).unlink()

        artifact = Artifact(novel_id="n1", file_name="strict.epub", format=OutputFormat.epub)
        out_path = files.resolve(artifact.output_file)

        if failure_kind == "empty_read_after_enum":
            orig_load_text = files.load_text

            def empty_on_ch2(path: str) -> str:
                if path == ch2.content_file:
                    return ""
                return orig_load_text(path)

            with patch.object(files, "load_text", side_effect=empty_on_ch2):
                with pytest.raises(LNException, match="Empty content for chapter 2"):
                    make_epub(work, artifact, chapter_ids=("c1", "c2"), strict=True)
        else:
            with pytest.raises(LNException, match="Missing content for chapter 2"):
                make_epub(work, artifact, chapter_ids=("c1", "c2"), strict=True)

        assert not out_path.exists()
    finally:
        engine.dispose()


@pytest.mark.parametrize("failure_kind", ["deleted_before_enum", "empty_read_after_enum"])
def test_packaged_workspace_cli_emits_no_output_when_selected_file_vanishes(tmp_path, failure_kind):
    repo_root = Path(__file__).resolve().parents[1]
    staged = tmp_path / "pkg"
    pkg_dir = staged / "lncrawl"
    shutil.copytree(repo_root / "lncrawl", pkg_dir)
    shutil.copytree(repo_root / "workspace" / "lncrawl", pkg_dir, dirs_exist_ok=True)
    (staged / "sources").symlink_to(repo_root / "sources")

    app_dir = tmp_path / "app"
    driver = f"""
import sys
from types import SimpleNamespace
from unittest.mock import patch

import lncrawl
from lncrawl.context import ctx
from lncrawl.core.taskman import TaskManager
from lncrawl.dao import Chapter, Novel, Volume

failure_kind = {failure_kind!r}
novel_url = "https://example.com/novel"
novel = Novel(id="n1", domain="example.com", url=novel_url, title="Story", chapter_count=2, volume_count=1)
vol = Volume(id="v1", novel_id="n1", serial=1, title="Volume 1")
chapters = [
    Chapter(id="c1", novel_id="n1", volume_id="v1", serial=1, url=f"{{novel_url}}/1", title="Ch 1"),
    Chapter(id="c2", novel_id="n1", volume_id="v1", serial=2, url=f"{{novel_url}}/2", title="Ch 2"),
]
taskman = TaskManager(workers=1)
fake_crawler = SimpleNamespace(
    can_login=False,
    taskman=taskman,
    scraper=SimpleNamespace(signal=None, close=lambda: None),
    close=lambda: taskman.close(),
)

def fake_fetch_novel(user_id, url, custom=None):
    with ctx.db.session() as sess:
        sess.add_all([novel, vol, *chapters])
        sess.commit()
    return novel

def fake_fetch_chapter(user_id, chapter_id, signal=None, custom=None, refresh=False, novel=None):
    ch = ctx.chapters.get(chapter_id)
    ctx.files.save_text(ch.content_file, f"<p>Prose {{ch.serial}}</p>")
    ch.is_done = True
    with ctx.db.session() as sess:
        sess.merge(ch)
        sess.commit()
    if failure_kind == "deleted_before_enum" and chapter_id == "c2":
        ctx.files.resolve(ch.content_file).unlink()
    return ch

orig_load_text = ctx.files.load_text
def maybe_empty_load(path):
    if failure_kind == "empty_read_after_enum" and path.endswith("000002.zst"):
        return ""
    return orig_load_text(path)

with (
    patch.object(ctx.sources, "load", lambda *a, **k: None),
    patch.object(ctx.sources, "close", lambda: None),
    patch.object(ctx.sources, "get_domain", lambda u: "example.com"),
    patch.object(ctx.sources, "get_source", lambda d: SimpleNamespace(is_disabled=False)),
    patch.object(ctx.sources, "init_crawler", lambda u: fake_crawler),
    patch.object(ctx.scraper, "exit_count", lambda: 1),
    patch.object(ctx.crawler, "fetch_novel", fake_fetch_novel),
    patch.object(ctx.crawler, "fetch_chapter", fake_fetch_chapter),
    patch.object(ctx.files, "load_text", side_effect=maybe_empty_load),
):
    sys.argv = ["lncrawl", "crawl", novel_url, "--all", "-f", "epub"]
    lncrawl.main()
"""
    script = tmp_path / f"run_{failure_kind}.py"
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
    assert error_events == [{"type": "error", "code": "invalid_epub"}], f"events={events}"
    assert output_events == []
