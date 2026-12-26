import errno
import json
import os
from pathlib import Path
import resource
import shutil
import subprocess
import sys
from types import SimpleNamespace
from unittest.mock import patch
import zipfile

import pytest
from sqlmodel import Session, SQLModel, create_engine

from lncrawl.commands.crawl.events import DEFAULT_MAX_OUTPUT_BYTES, resolve_output_size_limit
from lncrawl.context import ctx
from lncrawl.dao import Artifact, Chapter, ChapterImage, Novel, OutputFormat, Volume
from lncrawl.exceptions import OutputSizeLimitError
from lncrawl.services.binder import epub as epub_binder
from lncrawl.services.file import FileService


def _stage_workspace_package(tmp_path: Path) -> Path:
    repo_root = Path(__file__).resolve().parents[1]
    staged = tmp_path / "pkg"
    if not staged.exists():
        pkg_dir = staged / "lncrawl"
        shutil.copytree(repo_root / "lncrawl", pkg_dir)
        shutil.copytree(repo_root / "workspace" / "lncrawl", pkg_dir, dirs_exist_ok=True)
        (staged / "sources").symlink_to(repo_root / "sources")
    return staged


def _run_headless_crawl(
    staged: Path,
    app_dir: Path,
    *,
    image_sizes: tuple[int, ...],
    with_events: bool,
    fail_first_image: bool = False,
    max_output_bytes: int | None = None,
    inherited_hard_fsize: int | None = None,
) -> tuple[int, str, str, list[dict], list[Path]]:
    driver = f"""
import errno, random, sys
from types import SimpleNamespace
from unittest.mock import patch

import lncrawl
from lncrawl.context import ctx
from lncrawl.core.taskman import TaskManager
from lncrawl.dao import Chapter, Novel, Volume

novel_url = "https://example.com/novel"
novel = Novel(id="n1", domain="example.com", url=novel_url, title="Budget Book", chapter_count=1, volume_count=1)
vol = Volume(id="v1", novel_id="n1", serial=1, title="Volume 1")
ch = Chapter(id="c1", novel_id="n1", volume_id="v1", serial=1, url=f"{{novel_url}}/1", title="Chapter 1")
rng = random.Random(12345)
img_payloads = {{f"blob{{i}}": rng.randbytes(n) for i, n in enumerate({image_sizes!r}, 1)}}

def fake_download_image(url, output_file):
    if {fail_first_image} and output_file.stem == "blob1":
        raise OSError(errno.ENOSPC, "No space left on device")
    ctx.files.save(output_file, img_payloads[output_file.stem])

taskman = TaskManager(workers=1)
fake_crawler = SimpleNamespace(
    can_login=False,
    tier="legacy",
    version=1,
    download_image=fake_download_image,
    taskman=taskman,
    scraper=SimpleNamespace(signal=None, close=lambda: None),
    close=lambda: taskman.close(),
)

def fake_fetch_novel(user_id, url, custom=None):
    with ctx.db.session() as sess:
        sess.add_all([novel, vol, ch])
        sess.commit()
    return novel

def fake_fetch_chapter(user_id, chapter_id, signal=None, custom=None, refresh=False, novel=None):
    row = ctx.chapters.get(chapter_id)
    images = "".join(f'<p><img src="images/{{key}}.jpg" alt="{{key}}"/></p>' for key in img_payloads)
    ctx.files.save_text(row.content_file, "<p>Story text.</p>" + images)
    ctx.images.sync(row, {{key: f"https://example.com/{{key}}.jpg" for key in img_payloads}})
    row.is_done = True
    with ctx.db.session() as sess:
        sess.merge(row)
        sess.commit()
    return row

with (
    patch.object(ctx.sources, "load", lambda *a, **k: None),
    patch.object(ctx.sources, "close", lambda: None),
    patch.object(ctx.sources, "get_domain", lambda u: "example.com"),
    patch.object(ctx.sources, "get_source", lambda d: SimpleNamespace(is_disabled=False)),
    patch.object(ctx.sources, "init_crawler", lambda u: fake_crawler),
    patch.object(ctx.scraper, "exit_count", lambda: 1),
    patch.object(ctx.crawler, "fetch_novel", fake_fetch_novel),
    patch.object(ctx.crawler, "fetch_chapter", fake_fetch_chapter),
):
    sys.argv = ["lncrawl", "crawl", novel_url, "--all", "-f", "epub"]
    lncrawl.main()
"""
    script = app_dir.parent / f"driver_{app_dir.name}.py"
    script.write_text(driver, encoding="utf-8")

    env = os.environ.copy()
    env["PYTHONPATH"] = str(staged)
    env["LNCRAWL_DATA_PATH"] = str(app_dir)
    env.pop("WORKSPACE_LN_EVENTS", None)
    env.pop("WORKSPACE_LN_MAX_OUTPUT_BYTES", None)
    if max_output_bytes is not None:
        env["WORKSPACE_LN_MAX_OUTPUT_BYTES"] = str(max_output_bytes)

    def _preexec() -> None:
        if inherited_hard_fsize is not None:
            resource.setrlimit(resource.RLIMIT_FSIZE, (inherited_hard_fsize, inherited_hard_fsize))

    events: list[dict] = []
    if with_events:
        r_fd, w_fd = os.pipe()
        env["WORKSPACE_LN_EVENTS"] = str(w_fd)
        try:
            proc = subprocess.run(
                [sys.executable, str(script)],
                env=env,
                pass_fds=(w_fd,),
                preexec_fn=_preexec if inherited_hard_fsize is not None else None,
                capture_output=True,
                text=True,
                timeout=30,
            )
        finally:
            os.close(w_fd)
            raw = os.read(r_fd, 65536).decode("utf-8")
            os.close(r_fd)
        events = [json.loads(line) for line in raw.splitlines() if line.strip()]
    else:
        proc = subprocess.run(
            [sys.executable, str(script)],
            env=env,
            preexec_fn=_preexec if inherited_hard_fsize is not None else None,
            capture_output=True,
            text=True,
            timeout=30,
        )

    epubs = list(app_dir.rglob("*.epub")) if app_dir.exists() else []
    return proc.returncode, proc.stdout, proc.stderr, events, epubs


def test_default_budget_is_decoupled_from_events_pipe():
    assert resolve_output_size_limit({}) == DEFAULT_MAX_OUTPUT_BYTES
    assert resolve_output_size_limit({"WORKSPACE_LN_EVENTS": "99"}) == DEFAULT_MAX_OUTPUT_BYTES
    assert DEFAULT_MAX_OUTPUT_BYTES == (256 << 20)


def test_output_size_limit_boundaries_with_and_without_events_and_inherited_rlimit(tmp_path):
    staged = _stage_workspace_package(tmp_path)
    image_sizes = (70_000, 70_000)  # deterministic poorly compressible bytes

    # 1) Baseline run to measure exact final EPUB ZIP byte size (including central directory).
    rc, out, err, evs, epubs = _run_headless_crawl(
        staged, tmp_path / "baseline", image_sizes=image_sizes, with_events=True
    )
    assert rc == 0, f"stdout={out}, stderr={err}"
    assert len(epubs) == 1
    exact_zip_size = epubs[0].stat().st_size
    assert exact_zip_size > sum(image_sizes)

    # 2) Tightly under budget (+64 bytes margin for timestamp deflate variance): succeeds identically WITH and WITHOUT events pipe!
    under_limit = exact_zip_size + 64
    for with_events in (True, False):
        rc, out, err, evs, epubs = _run_headless_crawl(
            staged,
            tmp_path / f"under_limit_{with_events}",
            image_sizes=image_sizes,
            with_events=with_events,
            max_output_bytes=under_limit,
        )
        assert rc == 0, f"with_events={with_events}, stdout={out}, stderr={err}"
        assert len(epubs) == 1
        assert epubs[0].stat().st_size <= under_limit
        with zipfile.ZipFile(epubs[0], "r") as zf:
            assert zf.testzip() is None
            assert "EPUB/images/blob1.jpg" in zf.namelist()
        if with_events:
            assert [e for e in evs if e.get("type") == "output"]
            assert [e for e in evs if e.get("type") == "error"] == []

    # 3) Just above budget (-64 bytes -> ZIP central directory pushes over ceiling,
    #    and -4096 bytes -> entry write hits EFBIG): fails cleanly with NO partial artifact!
    for delta in (64, 4096):
        for with_events in (True, False):
            app_dir = tmp_path / f"over_{delta}_{with_events}"
            rc, out, err, evs, epubs = _run_headless_crawl(
                staged,
                app_dir,
                image_sizes=image_sizes,
                with_events=with_events,
                max_output_bytes=exact_zip_size - delta,
            )
            assert rc == 1, f"delta={delta} with_events={with_events} out={out} err={err}"
            assert epubs == [], f"partial artifact left behind: {epubs}"
            if with_events:
                assert [e for e in evs if e.get("type") == "output"] == []
                assert [e for e in evs if e.get("type") == "error"] == [
                    {"type": "error", "code": "file_size_limit"}
                ]

    # 4) Lower inherited hard RLIMIT_FSIZE (must not crash setup; enforces inherited hard limit!)
    inherited_under = exact_zip_size + 4096
    rc, out, err, evs, epubs = _run_headless_crawl(
        staged,
        tmp_path / "inherited_ok",
        image_sizes=image_sizes,
        with_events=True,
        max_output_bytes=exact_zip_size + 100_000,
        inherited_hard_fsize=inherited_under,
    )
    assert rc == 0, f"stdout={out}, stderr={err}"
    assert len(epubs) == 1

    inherited_over = exact_zip_size - 2048
    rc, out, err, evs, epubs = _run_headless_crawl(
        staged,
        tmp_path / "inherited_over",
        image_sizes=image_sizes,
        with_events=True,
        max_output_bytes=exact_zip_size + 100_000,
        inherited_hard_fsize=inherited_over,
    )
    assert rc == 1, f"stdout={out}, stderr={err}"
    assert epubs == []
    assert [e for e in evs if e.get("type") == "output"] == []
    assert [e for e in evs if e.get("type") == "error"] == [
        {"type": "error", "code": "file_size_limit"}
    ]

    # 5) Subsequent small job succeeds cleanly!
    rc, out, err, evs, epubs = _run_headless_crawl(
        staged,
        tmp_path / "small_followup",
        image_sizes=(4096,),
        with_events=True,
        max_output_bytes=exact_zip_size - 4096,
    )
    assert rc == 0, f"stdout={out}, stderr={err}"
    assert len(epubs) == 1
    assert [e for e in evs if e.get("type") == "output"]


def test_single_image_over_budget_stops_before_binding(tmp_path):
    rc, out, err, events, epubs = _run_headless_crawl(
        _stage_workspace_package(tmp_path),
        tmp_path / "oversized_image",
        image_sizes=(256_000,),
        with_events=True,
        max_output_bytes=150_000,
    )
    assert rc == 1, f"stdout={out}, stderr={err}"
    assert not epubs
    assert not any(e.get("phase") == "epub" for e in events)
    assert [e for e in events if e["type"] in ("error", "output")] == [
        {"type": "error", "code": "file_size_limit"}
    ]


def test_unrelated_image_write_error_remains_optional(tmp_path):
    rc, out, err, events, epubs = _run_headless_crawl(
        _stage_workspace_package(tmp_path),
        tmp_path / "optional_image",
        image_sizes=(4096, 4096),
        with_events=True,
        fail_first_image=True,
    )
    assert rc == 0, f"stdout={out}, stderr={err}"
    assert not any(e["type"] == "error" for e in events)
    assert len(epubs) == 1
    with zipfile.ZipFile(epubs[0]) as zf:
        assert "EPUB/images/blob1.jpg" not in zf.namelist()
        assert "EPUB/images/blob2.jpg" in zf.namelist()


class _TempFiles(FileService):
    def __init__(self, root: Path) -> None:
        self._root = root

    @property
    def root(self) -> Path:
        return self._root


@pytest.mark.parametrize(
    "injected_error",
    [
        OSError(errno.ENOSPC, "No space left on device"),
        zipfile.BadZipFile("corrupt zip"),
    ],
)
def test_arbitrary_disk_or_zip_error_is_not_misclassified_as_size_limit(
    monkeypatch, tmp_path, injected_error
):
    files = _TempFiles(tmp_path / "files")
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

        novel = Novel(id="n1", domain="example.com", url="https://example.com/n1", title="Story")
        vol = Volume(id="v1", novel_id="n1", serial=1, title="Volume 1")
        ch = Chapter(
            id="c1",
            novel_id="n1",
            volume_id="v1",
            serial=1,
            url="https://example.com/1",
            title="Ch 1",
            is_done=True,
        )
        with ctx.db.session() as sess:
            sess.add_all([novel, vol, ch])
            sess.commit()
        files.save_text(ch.content_file, "<p>Chapter text</p>")

        artifact = Artifact(novel_id="n1", file_name="book.epub", format=OutputFormat.epub)
        out_path = files.resolve(artifact.output_file)

        with patch.object(epub_binder.epub.EpubWriter, "write", side_effect=injected_error):
            with pytest.raises(type(injected_error)) as exc_info:
                epub_binder.make_epub(
                    work,
                    artifact,
                    chapter_ids=("c1",),
                    strict=True,
                    max_output_bytes=1024 * 1024,
                )
        assert not isinstance(exc_info.value, OutputSizeLimitError)
        assert not out_path.exists()
        assert list(work.glob("*.epub")) == []
    finally:
        engine.dispose()
