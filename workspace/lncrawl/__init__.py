"""Ranobe Workspace package entry point, staged instead of the desktop launcher."""

is_workspace = True


def main() -> None:
    import os
    import resource

    import typer
    from scraper.exceptions import Blocked, Poisoned

    from lncrawl.commands.crawl import app as crawl
    from lncrawl.commands.crawl.events import CrawlEvents
    from lncrawl.commands.dev.sources import check_sources
    from lncrawl.context import ctx
    from lncrawl.exceptions import ServerError

    app = typer.Typer(
        context_settings={"help_option_names": ["-h", "--help"]},
        no_args_is_help=True,
        add_completion=False,
        pretty_exceptions_show_locals=False,
    )
    app.add_typer(crawl)
    dev = typer.Typer(no_args_is_help=True)
    dev.command("check-sources", help="Validate bundled sources offline.")(check_sources)
    app.add_typer(dev, name="dev")

    @app.callback()
    def configure(context: typer.Context) -> None:
        context.call_on_close(ctx.destroy)
        ctx.logger.setup()
        ctx.config.load()

    if "WORKSPACE_LN_EVENTS" in os.environ:
        resource.setrlimit(resource.RLIMIT_FSIZE, (72 << 20, 72 << 20))
    try:
        app()
    except (Blocked, Poisoned) as error:
        CrawlEvents().send("error", code="source_blocked")
        raise SystemExit(1) from error
    except ServerError as error:
        if error.status_code in (401, 403, 429):
            CrawlEvents().send("error", code="source_blocked")
        raise
