"""Per-process chapter spool. Never open a persistent library or a configured DB."""

from tempfile import TemporaryDirectory

from sqlalchemy.engine import URL
import sqlmodel as sa

from lncrawl.config import APP_DIR
from lncrawl.dao import Chapter, ChapterImage, Novel, Volume


class DB:
    is_disposable_spool: bool = True

    def __init__(self) -> None:
        APP_DIR.mkdir(mode=0o700, parents=True, exist_ok=True)
        # A file, not SQLite :memory:, so concurrent download sessions share the same spool.
        self._temp = TemporaryDirectory(prefix="crawl-", dir=APP_DIR)
        url = URL.create("sqlite", database=f"{self._temp.name}/chapters.db")
        self.engine = sa.create_engine(url, connect_args={"timeout": 30})

    def bootstrap(self, reset_on_failure: bool = False) -> None:
        tables = [model.__table__ for model in (Novel, Volume, Chapter, ChapterImage)]
        sa.SQLModel.metadata.create_all(self.engine, tables=tables, checkfirst=False)

    def session(self) -> sa.Session:
        return sa.Session(self.engine, expire_on_commit=False)

    def close(self) -> None:
        self.engine.dispose()
        self._temp.cleanup()
