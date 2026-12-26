"""Ranobe Workspace package entry point, staged instead of the desktop launcher."""

is_workspace = True


def main() -> None:
    import logging
    import os
    import resource

    import typer

    from lncrawl.commands.crawl import app as crawl
    from lncrawl.commands.crawl.events import CrawlEvents, is_source_blocked_error
    from lncrawl.commands.dev.sources import check_sources
    from lncrawl.context import ctx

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
        ctx.logger.setup()
        ctx.config.load()

    if "WORKSPACE_LN_EVENTS" in os.environ:
        resource.setrlimit(resource.RLIMIT_FSIZE, (72 << 20, 72 << 20))
    failed = False
    try:
        app()
    except SystemExit as exc:
        failed = exc.code not in (0, None)
        raise
    except Exception as error:
        failed = True
        if is_source_blocked_error(error):
            CrawlEvents().send("error", code="source_blocked")
            raise SystemExit(1) from error
        raise
    except BaseException:
        failed = True
        raise
    finally:
        try:
            ctx.destroy()
        except Exception:
            if not failed:
                raise
            logging.getLogger(__name__).debug(
                "Cleanup error suppressed after crawl failure", exc_info=True
            )
