from __future__ import annotations

from contextlib import closing
import errno
import logging
import os
import re
from typing import Dict, List, Optional, Tuple

from rich import print
import typer

from ... import is_workspace
from ...context import ctx
from ...enums import OutputFormat
from .app import app
from .events import CrawlEvents, is_source_blocked_error, resolve_output_size_limit

logger = logging.getLogger(__name__)


def parse_chapter_ranges(value: str) -> List[Tuple[int, int]]:
    """Parse one-based chapter numbers into sorted, disjoint inclusive ranges."""
    if len(value) > 2048:
        raise ValueError("Chapter selection exceeds 2048 characters")
    ranges = []
    for part in value.split(","):
        match = re.fullmatch(
            r"[ \t\n\r\f\v]*([0-9]+)[ \t\n\r\f\v]*(?:-[ \t\n\r\f\v]*([0-9]+)[ \t\n\r\f\v]*)?", part
        )
        if not match:
            raise ValueError("Expected comma-separated chapter numbers or ranges")
        # Strip zeroes before conversion to avoid Python's integer string length limit.
        start = int(match.group(1).lstrip("0") or "0")
        end = int((match.group(2) or match.group(1)).lstrip("0") or "0")
        if start < 1 or end > 100000 or end < start:
            raise ValueError("Expected 1 <= start <= end <= 100000")
        ranges.append((start, end))

    merged: List[Tuple[int, int]] = []
    for start, end in sorted(ranges):
        if merged and start <= merged[-1][1] + 1:
            merged[-1] = (merged[-1][0], max(end, merged[-1][1]))
        else:
            merged.append((start, end))
    if sum(end - start + 1 for start, end in merged) > 20000:
        raise ValueError("Chapter selection exceeds 20000 unique chapters")
    return merged


def select_chapter_ids(novel, ranges: List[Tuple[int, int]]) -> List[str]:
    if ranges[-1][1] > novel.chapter_count:
        raise ValueError("Selection exceeds the chapter count")
    chapters: List[str] = []
    for start, end in ranges:
        ids = ctx.chapters.list_ids(novel_id=novel.id, offset=start - 1, limit=end - start + 1)
        if len(ids) != end - start + 1:
            raise ValueError("Selection exceeds the available chapter list")
        chapters.extend(ids)
    return chapters


@app.command(help="Crawl from novel page URL.")
def crawl(
    non_interactive: bool = typer.Option(
        False,
        "--noin",
        help="Disable interactive mode",
    ),
    range_all: Optional[bool] = typer.Option(
        None, "--all", is_flag=True, help="Download all chapters"
    ),
    range_first: Optional[int] = typer.Option(
        None, "--first", min=1, metavar="N", help="Download first few chapters"
    ),
    range_last: Optional[int] = typer.Option(
        None,
        "--last",
        min=1,
        metavar="N",
        help="Download latest few chapters",
    ),
    chapter_range: Optional[Tuple[int, int]] = typer.Option(
        None,
        "--range",
        metavar="START END",
        help="Download chapters START through END, inclusive (numbered from 1)",
    ),
    chapter_selection: Optional[str] = typer.Option(
        None,
        "--chapters",
        help="Download chapter numbers and inclusive ranges, e.g. 1,3-5,7",
    ),
    resume: bool = typer.Option(
        False,
        "--resume",
        "--missing",
        hidden=is_workspace,
        help="Download only chapters that have not been downloaded yet",
    ),
    refresh: bool = typer.Option(
        False,
        "--refresh",
        hidden=is_workspace,
        help="Re-download selected chapters even if they are already available",
    ),
    rate_limit: Optional[float] = typer.Option(
        None,
        "--rate-limit",
        min=0.01,
        metavar="N",
        help="Limit crawler tasks to N requests per second for this run",
    ),
    formats: List[OutputFormat] = typer.Option(
        [],
        "-f",
        "--format",
        show_choices=not is_workspace,
        help="Output format (epub)" if is_workspace else "Output formats",
    ),
    username: Optional[str] = typer.Option(
        None,
        "--user",
        hidden=is_workspace,
        help="Username/Email",
    ),
    password: Optional[str] = typer.Option(
        None,
        "--pass",
        hidden=is_workspace,
        help="Password/Token",
    ),
    url: str = typer.Argument(
        default=None,
        help="Novel details page URL.",
    ),
):
    from rich.console import Console
    from rich.panel import Panel

    from ...dao import Artifact
    from ...exceptions import ServerError
    from ...utils.file_tools import format_size, open_folder

    if is_workspace:
        non_interactive = True
        if username or password or resume or refresh:
            raise typer.BadParameter("Workspace jobs require a fresh download without credentials")
        if any(fmt != OutputFormat.epub for fmt in formats):
            raise typer.BadParameter("Workspace outputs EPUB only", param_hint="--format")
        formats = [OutputFormat.epub]
        if not url:
            raise typer.BadParameter("A novel page URL is required", param_hint="URL")
    selected_ranges = None
    if chapter_selection is not None:
        if chapter_range is not None or range_all or range_first or range_last or resume:
            raise typer.BadParameter("Do not combine --chapters with another chapter selection")
        try:
            selected_ranges = parse_chapter_ranges(chapter_selection)
        except ValueError as exc:
            raise typer.BadParameter(str(exc), param_hint="--chapters") from exc
    if chapter_range is not None:
        start, end = chapter_range
        if start < 1 or end < start:
            raise typer.BadParameter("Expected 1 <= START <= END", param_hint="--range")
        if range_all or range_first or range_last or resume:
            raise typer.BadParameter("Do not combine --range with another chapter selection")

    console = Console()

    if resume and refresh:
        print("[red]Cannot use --resume and --refresh together[/red]")
        raise typer.Exit(1)

    events = CrawlEvents()
    events.progress("source")
    ctx.setup()

    # ensure url
    if not url:
        if non_interactive:
            print("[red]Please enter a novel page URL[/red]")
            return
        from .prompts import prompt_url

        url = prompt_url()
    if not url:
        return

    # init crawler
    try:
        if is_workspace and ctx.sources.get_source(ctx.sources.get_domain(url)).is_disabled:
            events.send("error", code="unsupported_source")
            raise typer.Exit(1)
        crawler = ctx.sources.init_crawler(url)
        if rate_limit:
            ctx.scraper.set_rate_limit(url, rate_limit)
        can_login = getattr(crawler, "can_login", False)
    except ServerError as e:
        print(f"[red]{e.format(True)}[/red]")
        if is_workspace:
            events.send("error", code="unsupported_source")
            raise typer.Exit(1) from e
        return

    # get login details
    if can_login:
        if not (username and password):
            if not non_interactive:
                from .prompts import prompt_login_details

                username, password = prompt_login_details()
        if username and password:
            crawler.login(username, password)

    # fetch novel details
    with console.status("Fetching novel details..."):
        user_id = None if is_workspace else ctx.users.get_admin().id
        novel = ctx.crawler.fetch_novel(user_id, url, custom=crawler)
    print(
        Panel(
            "\n".join(
                filter(
                    None,
                    [
                        f"[cyan]{novel.url}[/cyan]",
                        f"[yellow][b]{novel.title}[/b][/yellow]",
                        f"[green]{novel.authors}[/green]" if novel.authors else None,
                        f"[i]{novel.volume_count} volumes, {novel.chapter_count} chapters[/i]",
                    ],
                )
            )
        )
    )

    if novel.chapter_count == 0:
        print("[red]No chapters to download[/red]")
        if is_workspace:
            events.send("error", code="no_chapters")
            raise typer.Exit(1)
        return

    # select chapters to download
    chapters: List[str] = []
    if selected_ranges is not None:
        try:
            chapters = select_chapter_ids(novel, selected_ranges)
        except ValueError as exc:
            events.send("error", code="range_unavailable")
            raise typer.BadParameter(str(exc), param_hint="--chapters") from exc
    elif chapter_range is not None:
        start, end = chapter_range
        if end > novel.chapter_count:
            events.send("error", code="range_unavailable")
            raise typer.BadParameter("END exceeds the chapter count", param_hint="--range")
        chapters = ctx.chapters.list_ids(novel_id=novel.id, offset=start - 1, limit=end - start + 1)
    elif not non_interactive and not (range_all or range_first or range_last):
        from .prompts import prompt_range_selection

        chapters = prompt_range_selection(novel)
    else:
        chapters = ctx.chapters.list_ids(
            novel_id=novel.id,
            is_crawled=False if resume else None,
            descending=bool(range_last),
            limit=range_last or range_first,
        )
    if not chapters:
        if resume:
            print("[green]All selected chapters are already downloaded[/green]")
        else:
            print("[red]No chapters to download[/red]")
        if is_workspace:
            raise typer.Exit(1)
        return

    if is_workspace:
        if len(chapters) > min(20000, int(os.getenv("WORKSPACE_LN_LIMIT", "20000"))):
            events.send("error", code="chapter_limit")
            raise typer.Exit(1)
        if chapter_range and len(chapters) != chapter_range[1] - chapter_range[0] + 1:
            events.send("error", code="range_unavailable")
            raise typer.Exit(1)
        if range_all and len(chapters) != novel.chapter_count:
            events.send("error", code="chapter_failed")
            raise typer.Exit(1)
        events.progress("chapters", 0, len(chapters))

    # select formats to bind
    if not formats:
        if non_interactive:
            formats = list(OutputFormat)
        else:
            from .prompts import prompt_format_selection

            formats = prompt_format_selection()

    # A custom crawler pins all tasks to the same scraper session. For a
    # Workspace pool let prepare_crawler own each chapter session instead:
    # ScraperService assigns the next exit and keeps its pacing state.
    exits = ctx.scraper.exit_count() if is_workspace and not username else 1
    taskman = crawler.taskman
    if exits > 1:
        taskman.init_executor(min(len(chapters), exits, ctx.config.crawler.runner_concurrency))

    unique_chapters = list(dict.fromkeys(chapters))
    prev_scraper_signal = crawler.scraper.signal
    if is_workspace and exits == 1:
        crawler.scraper.signal = taskman.signal

    chapter_downloads = taskman.resolve_bounded(
        unique_chapters if is_workspace else sorted(unique_chapters),
        lambda chapter_id: taskman.submit_task(
            ctx.crawler.fetch_chapter,
            user_id,
            chapter_id,
            signal=taskman.signal if is_workspace else None,
            custom=None if exits > 1 else crawler,
            refresh=refresh,
            novel=novel,
        ),
        desc="Chapters",
        unit=" c",
        fail_fast=is_workspace,
        drain_on_exit=is_workspace,
    )
    fetched_chapters: List[str] = []
    failed_chapters: List[str] = []
    completed = 0
    try:
        with closing(chapter_downloads):
            for chapter_id, chapter, failed in chapter_downloads:
                if failed:
                    failed_chapters.append(chapter_id)
                if chapter:
                    fetched_chapters.append(chapter.id)
                    if is_workspace:
                        if not chapter.is_done:
                            failed_chapters.append(chapter_id)
                            break
                        completed += 1
                        events.progress("chapters", completed, len(unique_chapters))
                elif is_workspace:
                    failed_chapters.append(chapter_id)
                    break
    except Exception as exc:
        if is_workspace:
            if is_source_blocked_error(exc):
                raise
            print(f"[red]Chapter download failed: {exc}[/red]")
            events.send("error", code="chapter_failed")
            raise typer.Exit(1) from exc
        raise
    finally:
        if is_workspace and exits == 1:
            crawler.scraper.signal = prev_scraper_signal

    if failed_chapters:
        failed_chapters.sort()
        print(f"[red]{len(failed_chapters)} chapter(s) failed to download[/red]")
        for chapter in ctx.chapters.get_many(failed_chapters[:10]):
            print(f"[red]- Chapter {chapter.serial}: {chapter.title}[/red]")
        if len(failed_chapters) > 10:
            print(f"[red]... and {len(failed_chapters) - 10} more[/red]")

    if is_workspace and completed != len(unique_chapters):
        print(f"[red]Only {completed} of {len(unique_chapters)} chapters downloaded[/red]")
        events.send("error", code="chapter_failed")
        raise typer.Exit(1)

    # Images are read after the chapter writes have committed, including saved
    # images for chapters that were already available or came back empty.
    image_ids = sorted(set(ctx.images.iter_ids_for_chapters(fetched_chapters)))
    if image_ids:
        events.progress("images")

        def fetch_image(image_id: str) -> Optional[OSError]:
            try:
                ctx.crawler.fetch_image(
                    user_id, image_id, custom=crawler, refresh=refresh, novel=novel
                )
            except OSError as exc:
                # The bounded queue treats download errors as optional. Pass a
                # spool size violation back to the CLI before it can bind a partial book.
                if is_workspace and exc.errno == errno.EFBIG:
                    return exc
                raise
            return None

        image_downloads = taskman.resolve_bounded(
            image_ids,
            lambda image_id: taskman.submit_task(fetch_image, image_id),
            desc="Images",
            unit=" img",
            drain_on_exit=is_workspace,
        )
        failed_images = 0
        with closing(image_downloads):
            for _, size_error, failed in image_downloads:
                if size_error is not None:
                    events.send("error", code="file_size_limit")
                    raise typer.Exit(1) from size_error
                failed_images += failed
        if failed_images:
            print(f"[red]{failed_images} image(s) failed to download[/red]")

    # create artifacts
    events.progress("epub")
    format_set = set(formats)
    if OutputFormat.epub in format_set or (format_set & ctx.binder.depends_on_epub):
        format_set -= set([OutputFormat.epub])
        formats = [OutputFormat.epub] + list(format_set)
    else:
        formats = list(format_set)

    from ...exceptions import LNException, OutputSizeLimitError

    max_output_bytes = resolve_output_size_limit() if is_workspace else None
    artifacts: Dict[OutputFormat, Artifact] = {}
    for fmt in formats:
        with console.status(f"Generating {fmt}..."):
            try:
                artifact = ctx.binder.make_artifact(
                    novel.id,
                    novel.title,
                    format=fmt,
                    user_id=user_id,
                    epub=artifacts.get(OutputFormat.epub),
                    chapter_ids=tuple(unique_chapters) if is_workspace else None,
                    strict=is_workspace,
                    max_output_bytes=max_output_bytes,
                )
            except OutputSizeLimitError as exc:
                if is_workspace:
                    print(f"[red]Failed to generate [b]{fmt.value}[/b]: {exc}[/red]")
                    events.send("error", code="file_size_limit")
                    raise typer.Exit(1) from exc
                raise
            except LNException as exc:
                if is_workspace:
                    print(f"[red]Failed to generate [b]{fmt.value}[/b]: {exc}[/red]")
                    events.send("error", code="invalid_epub")
                    raise typer.Exit(1) from exc
                raise
        if artifact.is_available:
            artifacts[fmt] = artifact
            file = ctx.files.resolve(artifact.output_file)
            size = format_size(artifact.file_size or 0)
            print(f"[b]{fmt}[/b] ({size}): [cyan]{file}[/cyan]")
            events.send("output", path=str(file))
        else:
            print(f"[red]Failed to generate [b]{fmt.value}[/b][/red]")

    if is_workspace and not artifacts:
        events.send("error", code="invalid_epub")
        raise typer.Exit(1)
    if not non_interactive:
        from .prompts import prompt_open_artifact_folder

        if prompt_open_artifact_folder():
            cover_file = ctx.files.resolve(novel.cover_file)
            open_folder(cover_file.parent / "artifacts")
