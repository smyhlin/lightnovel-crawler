from concurrent.futures import Future
from contextlib import closing
from pathlib import Path
from threading import Event
from types import SimpleNamespace
from unittest.mock import Mock, call, patch

import pytest
from sqlalchemy import event
from sqlmodel import Session, SQLModel, create_engine

from lncrawl.commands.crawl.crawl import parse_chapter_ranges, select_chapter_ids
from lncrawl.context import ctx
from lncrawl.core.taskman import TaskManager
from lncrawl.dao import Chapter, ChapterImage, Novel, Volume


def test_selection_merges_and_sorts_overlaps_and_whitespace():
    assert parse_chapter_ranges(" 7, 003 - 5, 1, 4-6, 1 ") == [(1, 1), (3, 7)]


def test_selection_limit_counts_unique_chapters():
    assert parse_chapter_ranges("1-20000,100-20000") == [(1, 20000)]
    with pytest.raises(ValueError):
        parse_chapter_ranges("1-20000,20001")


@pytest.mark.parametrize(
    "selection",
    [
        "",
        "1,",
        ",1",
        "1,,2",
        "0",
        "2-1",
        "1-100001",
        "100001",
        "1-",
        "-1",
        "1 - -2",
        "1 2",
        "１",
        "1\u00a0,2",
        "9" * 2049,
    ],
)
def test_selection_rejects_invalid_input(selection):
    with pytest.raises(ValueError):
        parse_chapter_ranges(selection)


def test_selection_maps_positions_in_grouped_order():
    novel = SimpleNamespace(id="novel", chapter_count=10)
    with patch("lncrawl.commands.crawl.crawl.ctx.chapters") as chapters:
        chapters.list_ids.side_effect = [["one"], ["three", "four", "five"]]
        assert select_chapter_ids(novel, parse_chapter_ranges("3-5,1,4")) == [
            "one",
            "three",
            "four",
            "five",
        ]
        assert chapters.list_ids.call_args_list == [
            call(novel_id="novel", offset=0, limit=1),
            call(novel_id="novel", offset=2, limit=3),
        ]


def test_selection_rejects_out_of_toc_and_short_query():
    novel = SimpleNamespace(id="novel", chapter_count=3)
    with patch("lncrawl.commands.crawl.crawl.ctx.chapters") as chapters:
        with pytest.raises(ValueError):
            select_chapter_ids(novel, [(4, 4)])
        chapters.list_ids.assert_not_called()
        chapters.list_ids.return_value = ["one"]
        with pytest.raises(ValueError):
            select_chapter_ids(novel, [(1, 2)])


def test_download_queue_limits_pending_results_and_reports_errors(capsys):
    submitted = []

    def submit(item: int) -> Future[int]:
        submitted.append(item)
        future: Future[int] = Future()
        if item == 3:
            future.set_exception(ValueError("unavailable chapter"))
        else:
            future.set_result(item * 10)
        return future

    with patch.object(ctx.logger, "progress_bar", False), closing(TaskManager(workers=2)) as tasks:
        with closing(
            tasks.resolve_bounded(range(50), submit, desc="Chapters", unit=" c")
        ) as results:
            first = next(results)
            assert submitted == [0, 1, 2, 3]
            outcomes = {item: (value, failed) for item, value, failed in (first, *results)}

    assert outcomes == {
        item: (None, True) if item == 3 else (item * 10, False) for item in range(50)
    }
    assert "ValueError('unavailable chapter')" in capsys.readouterr().out


def test_download_queue_cancels_pending_work_without_losing_finished_errors():
    submitted: dict[int, Future[int]] = {}

    def submit(item: int) -> Future[int]:
        future: Future[int] = Future()
        submitted[item] = future
        if item == 0:
            future.set_result(10)
        return future

    with patch.object(ctx.logger, "progress_bar", False), closing(TaskManager(workers=2)) as tasks:
        with closing(
            tasks.resolve_bounded(range(50), submit, desc="Images", unit=" img")
        ) as results:
            assert next(results) == (0, 10, False)
            submitted[1].set_exception(ValueError("unavailable image"))
            tasks.signal.set()
            assert list(results) == [(1, None, True)]

    assert list(submitted) == [0, 1, 2, 3]
    assert submitted[2].cancelled() and submitted[3].cancelled()


@pytest.mark.parametrize("owns_crawler", [True, False])
def test_crawler_cleanup_preserves_signal_and_ownership(owns_crawler, monkeypatch):
    previous_signal = Event()
    signal = Event()
    crawler = SimpleNamespace(scraper=SimpleNamespace(signal=previous_signal), close=Mock())
    monkeypatch.setattr(ctx, "sources", SimpleNamespace(init_crawler=lambda _: crawler))

    with pytest.raises(ValueError, match="download failed"):
        with ctx.crawler.prepare_crawler(
            None, "https://example.com/novel", signal, None if owns_crawler else crawler
        ) as live:
            assert live.scraper.signal is signal
            raise ValueError("download failed")

    assert crawler.scraper.signal is previous_signal
    if owns_crawler:
        crawler.close.assert_called_once_with()
    else:
        crawler.close.assert_not_called()


def test_batched_image_lookup_uses_only_selected_committed_chapters(monkeypatch, tmp_path):
    engine = create_engine("sqlite://")
    monkeypatch.setattr(ctx, "db", SimpleNamespace(session=lambda: Session(engine)))
    monkeypatch.setattr(
        ctx,
        "files",
        SimpleNamespace(
            resolve=lambda path: tmp_path / path, exists=lambda path: (tmp_path / path).is_file()
        ),
    )
    chapter_ids = [f"chapter-{i}" for i in range(1001)]
    url = "https://example.com/novel"
    novel = Novel(id="novel", domain="example.com", url=url, title="Novel")
    chapters = [
        Chapter(id=chapter_id, novel_id=novel.id, serial=i, url=f"{url}/{i}", title=f"Chapter {i}")
        for i, chapter_id in enumerate(
            [chapter_ids[0], chapter_ids[500], chapter_ids[-1], "other"], 1
        )
    ]
    select_sizes = []

    @event.listens_for(engine, "before_cursor_execute")
    def record_select(_connection, _cursor, statement, parameters, _context, _executemany):
        if statement.startswith("SELECT"):
            select_sizes.append(len(parameters))

    try:
        # The Workspace spool does not include the desktop job or artifact tables.
        tables = [model.__table__ for model in (Novel, Volume, Chapter, ChapterImage)]
        SQLModel.metadata.create_all(engine, tables=tables)
        with ctx.db.session() as session:
            session.add(novel)
            session.add_all(chapters)
            session.commit()
            session.refresh(novel)
            for chapter in chapters:
                session.refresh(chapter)
        images = ctx.images
        for chapter in chapters:
            images.sync(chapter, {f"image-{chapter.serial}": f"{url}/image-{chapter.serial}"})

        select_sizes.clear()
        assert set(images.iter_ids_for_chapters(chapter_ids)) == {"image-1", "image-2", "image-3"}
        assert 0 < len(select_sizes) <= 3
        assert max(select_sizes) < 999

        removed_file = ctx.files.resolve(images.get("image-1").image_file)
        removed_file.parent.mkdir(parents=True)
        removed_file.write_bytes(b"existing image")
        chapter_file = ctx.files.resolve(chapters[0].content_file)
        chapter_file.parent.mkdir(parents=True)
        chapter_file.write_bytes(b"existing chapter")
        crawler = SimpleNamespace(scraper=SimpleNamespace(signal=None), tier="legacy", version=1)
        with patch("lncrawl.services.crawler.is_workspace", True):
            select_sizes.clear()
            saved = ctx.crawler.fetch_chapter(None, chapter_ids[0], custom=crawler, novel=novel)
            image = ctx.crawler.fetch_image(None, "image-1", custom=crawler, novel=novel)
            assert saved.id == chapter_ids[0] and image.id == "image-1"
            assert len(select_sizes) == 2
        images.sync(chapters[0], {})
        assert not removed_file.exists()
        assert set(images.iter_ids_for_chapters(chapter_ids)) == {"image-2", "image-3"}
    finally:
        engine.dispose()


def test_download_queue_fail_fast_stops_admission_and_propagates_error():
    from scraper.exceptions import Blocked, Layer

    submitted = []

    def submit(item: int) -> Future[int]:
        submitted.append(item)
        future: Future[int] = Future()
        if item == 0:
            future.set_exception(Blocked(Layer.ACCESS, "blocked"))
        return future

    with patch.object(ctx.logger, "progress_bar", False), closing(TaskManager(workers=2)) as tasks:
        with pytest.raises(Blocked):
            with closing(
                tasks.resolve_bounded(
                    range(50),
                    submit,
                    desc="Chapters",
                    unit=" c",
                    fail_fast=True,
                    drain_on_exit=True,
                )
            ) as results:
                list(results)

    assert submitted == [0]
    assert tasks.signal.is_set()


def test_download_queue_preserves_trigger_when_earlier_worker_aborts_on_signal():
    from scraper.exceptions import Blocked, Layer

    from lncrawl.exceptions import AbortedException

    active: Future[int] = Future()
    active.set_running_or_notify_cancel()
    blocked: Future[int] = Future()
    trigger = Blocked(Layer.ACCESS, "blocked")
    blocked.set_exception(trigger)

    class AbortOnSignal(Event):
        def set(self) -> None:
            super().set()
            if not active.done():
                active.set_exception(AbortedException())

    with (
        patch.object(ctx.logger, "progress_bar", False),
        closing(TaskManager(workers=2, signal=AbortOnSignal())) as tasks,
    ):
        with pytest.raises(Blocked) as caught:
            list(
                tasks.resolve_bounded(
                    [active, blocked],
                    lambda future: future,
                    desc="Chapters",
                    unit=" c",
                    fail_fast=True,
                    drain_on_exit=True,
                )
            )
    assert caught.value is trigger
    assert isinstance(active.exception(), AbortedException)


def test_source_blocked_ignores_implicit_context_and_stops_at_cause_cycles():
    from scraper.exceptions import Blocked, Layer

    from lncrawl.commands.crawl.events import is_source_blocked_error

    error = RuntimeError("parse failure")
    error.__context__ = Blocked(Layer.ACCESS, "unrelated request")
    error.__cause__ = ValueError("bad chapter")
    error.__cause__.__cause__ = error
    assert not is_source_blocked_error(error)


def test_download_queue_drain_joins_active_worker_before_cleanup_and_ignores_unrelated_pool():
    from concurrent.futures import ThreadPoolExecutor
    from threading import Event as ThreadEvent

    from scraper.exceptions import Blocked, Layer

    events_order = []
    submitted = []
    active_started = ThreadEvent()
    release_active = ThreadEvent()
    window_filled = ThreadEvent()
    queued: list[Future[int]] = []
    unrelated_release = ThreadEvent()

    def run_item(item: int) -> int:
        if item == 0:
            assert active_started.wait(timeout=5)
            assert window_filled.wait(timeout=5)
            raise Blocked(Layer.ACCESS, "rate limited")
        if item == 1:
            active_started.set()
            assert release_active.wait(timeout=5)
            events_order.append("active_persisted")
            return 10
        raise AssertionError("only the two active workers should start")

    unrelated_pool = ThreadPoolExecutor(max_workers=1)
    unrelated_future = unrelated_pool.submit(unrelated_release.wait, 5)
    try:
        with (
            patch.object(ctx.logger, "progress_bar", False),
            closing(TaskManager(workers=2)) as tasks,
        ):

            def submit(item: int) -> Future[int]:
                submitted.append(item)
                if item < 2:
                    return tasks.submit_task(run_item, item)
                # Keep the queued work pending until cancelled. Do not race the
                # executor's next dequeue against the first worker's failure.
                queued.append(Future())
                if item == 3:
                    window_filled.set()
                return queued[-1]

            # Release active worker from another thread shortly after signal is set.
            from threading import Thread

            def release_when_signaled() -> None:
                assert tasks.signal.wait(timeout=5)
                release_active.set()

            releaser = Thread(target=release_when_signaled, daemon=True)
            releaser.start()

            with pytest.raises(Blocked):
                with closing(
                    tasks.resolve_bounded(
                        range(20),
                        submit,
                        desc="Chapters",
                        unit=" c",
                        fail_fast=True,
                        drain_on_exit=True,
                    )
                ) as results:
                    list(results)
            events_order.append("spool_cleanup")
            releaser.join(timeout=5)

        assert submitted == [0, 1, 2, 3]
        assert len(queued) == 2 and all(f.cancelled() for f in queued)
        assert events_order == ["active_persisted", "spool_cleanup"]
        assert not unrelated_future.done()
    finally:
        unrelated_release.set()
        unrelated_pool.shutdown(wait=True)


def test_download_queue_cleanup_error_does_not_mask_original_failure():
    from scraper.exceptions import Poisoned

    def submit(item: int) -> Future[int]:
        future: Future[int] = Future()
        if item == 0:
            future.set_exception(Poisoned("https://example.com/1", "decoy"))
        return future

    with patch.object(ctx.logger, "progress_bar", False), closing(TaskManager(workers=2)) as tasks:
        with patch.object(tasks, "cancel_futures", side_effect=RuntimeError("cleanup boom")):
            with pytest.raises(Poisoned):
                with closing(
                    tasks.resolve_bounded(
                        range(10),
                        submit,
                        desc="Chapters",
                        unit=" c",
                        fail_fast=True,
                        drain_on_exit=True,
                    )
                ) as results:
                    list(results)


def _stage_workspace_package(tmp_path: Path) -> Path:
    import shutil

    repo_root = Path(__file__).resolve().parents[1]
    staged = tmp_path / "pkg"
    pkg_dir = staged / "lncrawl"
    shutil.copytree(repo_root / "lncrawl", pkg_dir)
    shutil.copytree(repo_root / "workspace" / "lncrawl", pkg_dir, dirs_exist_ok=True)
    (staged / "sources").symlink_to(repo_root / "sources")
    return staged


@pytest.mark.parametrize(
    "scenario,expected_code",
    [
        ("blocked", "source_blocked"),
        ("blocked_toc", "source_blocked"),
        ("poisoned", "source_blocked"),
        ("http_429", "source_blocked"),
        ("server_403", "source_blocked"),
        ("server_500", "chapter_failed"),
        ("generic", "chapter_failed"),
        ("unfinished", "chapter_failed"),
        ("cancelled", "chapter_failed"),
    ],
)
def test_packaged_workspace_cli_failfast_and_drain_subprocess(tmp_path, scenario, expected_code):
    import json
    import os
    import subprocess
    import sys

    staged = _stage_workspace_package(tmp_path)
    app_dir = tmp_path / "app"
    trace_path = tmp_path / "trace.json"

    driver = f"""
import json, os, sys
from pathlib import Path
from threading import Event, Thread
from types import SimpleNamespace
from unittest.mock import patch

import requests
from scraper.exceptions import Blocked, Layer, Poisoned

import lncrawl
from lncrawl.context import ctx
from lncrawl.core.taskman import TaskManager
from lncrawl.dao import Chapter, Novel, Volume
from lncrawl.exceptions import LNException, ServerError

scenario = {scenario!r}
trace_path = Path({str(trace_path)!r})
trace = {{
    "submitted": [],
    "timeline": [],
    "image_calls": 0,
    "binder_calls": 0,
    "writes_after_cleanup": 0,
    "cleanup_done": False,
}}

active_started = Event()
release_active = Event()

orig_db_close = None

def run():
    novel_url = "https://example.com/novel"
    novel = Novel(id="n1", domain="example.com", url=novel_url, title="Test Novel", chapter_count=12, volume_count=1)
    vol = Volume(id="v1", novel_id="n1", serial=1, title="Volume 1")
    chapters = [
        Chapter(id=f"c{{i:02d}}", novel_id="n1", volume_id="v1", serial=i, url=f"{{novel_url}}/{{i}}", title=f"Ch {{i}}")
        for i in range(1, 13)
    ]

    taskman = TaskManager(workers=2)
    fake_crawler = SimpleNamespace(
        can_login=False,
        taskman=taskman,
        scraper=SimpleNamespace(signal=None, close=lambda: None),
        close=lambda: taskman.close(),
    )

    def fake_fetch_novel(user_id, url, custom=None):
        if scenario == "blocked_toc":
            raise LNException("Failed to parse chapter list") from Blocked(Layer.ACCESS, "blocked")
        with ctx.db.session() as sess:
            sess.add(novel)
            sess.add(vol)
            sess.add_all(chapters)
            sess.commit()
        return novel

    def fake_fetch_chapter(user_id, chapter_id, signal=None, custom=None, refresh=False, novel=None):
        trace["submitted"].append(chapter_id)
        if chapter_id == "c01":
            if scenario == "blocked":
                active_started.wait(timeout=5)
                raise Blocked(Layer.ACCESS, "blocked")
            if scenario == "poisoned":
                raise Poisoned(f"{{novel_url}}/1", "decoy")
            if scenario == "http_429":
                resp = requests.Response()
                resp.status_code = 429
                raise requests.HTTPError("too many requests", response=resp)
            if scenario == "server_403":
                raise ServerError(403, "Forbidden")
            if scenario == "server_500":
                raise ServerError(500, "Server error")
            if scenario == "generic":
                raise RuntimeError("boom")
            if scenario == "unfinished":
                ch = ctx.chapters.get(chapter_id)
                ch.is_done = False
                return ch
            if scenario == "cancelled":
                taskman.signal.set()
                ch = ctx.chapters.get(chapter_id)
                ch.is_done = False
                return ch
        if chapter_id == "c02" and scenario == "blocked":
            active_started.set()
            assert release_active.wait(timeout=5)
            if trace["cleanup_done"]:
                trace["writes_after_cleanup"] += 1
            with ctx.db.session() as sess:
                ch = sess.get(Chapter, chapter_id)
                ch.is_done = True
                sess.add(ch)
                sess.commit()
            trace["timeline"].append("active_worker_committed")
            return ctx.chapters.get(chapter_id)
        ch = ctx.chapters.get(chapter_id)
        if signal and signal.is_set():
            return ch
        ch.is_done = True
        return ch

    if scenario == "blocked":
        def releaser():
            assert taskman.signal.wait(timeout=5)
            release_active.set()
        Thread(target=releaser, daemon=True).start()

    def fake_fetch_image(*args, **kwargs):
        trace["image_calls"] += 1

    def fake_make_artifact(*args, **kwargs):
        trace["binder_calls"] += 1

    orig_destroy = ctx.destroy
    def wrapped_destroy():
        trace["timeline"].append("spool_cleanup_start")
        trace["cleanup_done"] = True
        orig_destroy()
        trace["timeline"].append("spool_cleanup_end")
        if scenario == "blocked":
            raise OSError("simulated cleanup failure")

    with (
        patch.object(ctx.sources, "load", lambda *a, **k: None),
        patch.object(ctx.sources, "get_domain", lambda u: "example.com"),
        patch.object(ctx.sources, "get_source", lambda d: SimpleNamespace(is_disabled=False)),
        patch.object(ctx.sources, "init_crawler", lambda u: fake_crawler),
        patch.object(ctx.scraper, "exit_count", lambda: 2),
        patch.object(ctx.crawler, "fetch_novel", fake_fetch_novel),
        patch.object(ctx.crawler, "fetch_chapter", fake_fetch_chapter),
        patch.object(ctx.crawler, "fetch_image", fake_fetch_image),
        patch.object(ctx.binder, "make_artifact", fake_make_artifact),
        patch.object(ctx, "destroy", wrapped_destroy),
    ):
        sys.argv = ["lncrawl", "crawl", novel_url, "--all", "-f", "epub"]
        try:
            lncrawl.main()
        finally:
            trace_path.write_text(json.dumps(trace), encoding="utf-8")

run()
"""
    script_path = tmp_path / f"run_{scenario}.py"
    script_path.write_text(driver, encoding="utf-8")

    r_fd, w_fd = os.pipe()
    env = os.environ.copy()
    env["PYTHONPATH"] = str(staged)
    env["LNCRAWL_DATA_PATH"] = str(app_dir)
    env["WORKSPACE_LN_EVENTS"] = str(w_fd)
    try:
        proc = subprocess.run(
            [sys.executable, str(script_path)],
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
    assert error_events == [{"type": "error", "code": expected_code}], f"events={events}"
    assert output_events == []

    trace = json.loads(trace_path.read_text(encoding="utf-8"))
    assert len(trace["submitted"]) <= 4, f"submitted too many chapters: {trace['submitted']}"
    assert trace["image_calls"] == 0
    assert trace["binder_calls"] == 0
    assert trace["writes_after_cleanup"] == 0
    if scenario == "blocked":
        assert trace["timeline"].index("active_worker_committed") < trace["timeline"].index(
            "spool_cleanup_start"
        )


def test_standalone_crawl_continues_remaining_chapters_after_failure(tmp_path):
    import json
    import os
    import subprocess
    import sys

    app_dir = tmp_path / "app"
    trace_path = tmp_path / "trace.json"
    repo_root = Path(__file__).resolve().parents[1]

    driver = f"""
import json, sys
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

import lncrawl
from lncrawl.commands.crawl import app as crawl_app
from lncrawl.context import ctx
from lncrawl.core.taskman import TaskManager
from lncrawl.dao import Chapter, Novel, Volume

trace_path = Path({str(trace_path)!r})
attempted = []

novel_url = "https://example.com/novel"
novel = Novel(id="n1", domain="example.com", url=novel_url, title="Test Novel", chapter_count=6, volume_count=1)
vol = Volume(id="v1", novel_id="n1", serial=1, title="Volume 1")
chapters = [
    Chapter(id=f"c{{i:02d}}", novel_id="n1", volume_id="v1", serial=i, url=f"{{novel_url}}/{{i}}", title=f"Ch {{i}}")
    for i in range(1, 7)
]
taskman = TaskManager(workers=2)
fake_crawler = SimpleNamespace(
    can_login=False,
    taskman=taskman,
    scraper=SimpleNamespace(signal=None, close=lambda: None),
    close=lambda: taskman.close(),
)

def fake_fetch_novel(user_id, url, custom=None):
    with ctx.db.session() as sess:
        sess.add(novel)
        sess.add(vol)
        sess.add_all(chapters)
        sess.commit()
    return novel

def fake_fetch_chapter(user_id, chapter_id, signal=None, custom=None, refresh=False, novel=None):
    attempted.append(chapter_id)
    if chapter_id == "c01":
        raise RuntimeError("transient error")
    ch = ctx.chapters.get(chapter_id)
    ch.is_done = True
    return ch

assert lncrawl.is_workspace is False
with (
    patch.object(ctx.sources, "load", lambda *a, **k: None),
    patch.object(ctx.sources, "close", lambda: None),
    patch.object(ctx.sources, "init_crawler", lambda u: fake_crawler),
    patch.object(ctx.crawler, "fetch_novel", fake_fetch_novel),
    patch.object(ctx.crawler, "fetch_chapter", fake_fetch_chapter),
    patch.object(ctx.binder, "make_artifact", lambda *a, **k: SimpleNamespace(is_available=False)),
):
    try:
        crawl_app(["--noin", "--all", "-f", "epub", novel_url], standalone_mode=False)
    finally:
        trace_path.write_text(json.dumps(sorted(attempted)), encoding="utf-8")
        ctx.destroy()
"""
    script_path = tmp_path / "run_standalone.py"
    script_path.write_text(driver, encoding="utf-8")
    env = os.environ.copy()
    env["PYTHONPATH"] = str(repo_root)
    env["LNCRAWL_DATA_PATH"] = str(app_dir)
    env["PYTHON_DOTENV_DISABLED"] = "1"
    env.pop("DATABASE_URL", None)
    env.pop("LNCRAWL_CONFIG", None)
    proc = subprocess.run(
        [sys.executable, str(script_path)],
        env=env,
        capture_output=True,
        text=True,
        timeout=30,
    )
    assert proc.returncode == 0, f"rc={proc.returncode}, stdout={proc.stdout}, stderr={proc.stderr}"
    attempted = json.loads(trace_path.read_text(encoding="utf-8"))
    assert attempted == [f"c{i:02d}" for i in range(1, 7)]
